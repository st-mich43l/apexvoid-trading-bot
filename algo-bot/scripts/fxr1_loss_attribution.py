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

PR-WR1 (XAU win-rate attribution, ``--symbol XAU --f1-from <deploy> --sl60-from <deploy> [--redis-metrics file]``): the same trades, three regimes (pre-F1, F1, SL60), and per
trade the best move before the stop (MFE in R, bucketed for the full stops), the minutes from the confirmation bar's close to the first fill, and the regime. The report adds the
F1 check, win rate and expectancy by regime (bootstrap by trading day), where the losers come from, the separating factors on the current system with a day-bootstrap CI of the
mean-R difference, and one pre-registered verdict (FILTER / GEOMETRY / INSUFFICIENT). ``--redis-metrics`` is a text file of ``HGETALL auto_trade:metrics:XAU:*`` taken beside
the run (this script never opens a connection). Read-only; nothing is implemented.

PR-REG1 (did the 17 Dec deploy make the strategies worse, ``--reg1 --math1-at --sl60-at --risk-at --plans DIR --redis-metrics file``): the same trades before and after the
MATH1 deploy, and a counterfactual on the same bars. ``DIR`` holds, per variant (``i`` master, ``ii`` master with the four zone strategies' MATH1 width formula set back to
the fixed price, ``iii`` MATH1 reverted) and symbol, ``<variant>-<symbol>.env.jsonl`` (``cmd/replay -envelopes-out``) and ``<variant>-<symbol>.plans.jsonl``
(``par1_go_plans.py``); ``par1_model.py`` fills them. Writes ``reg1.md`` with the pre-registered verdicts. Read-only.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import datetime as dt
import json
import math
import random
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import par1_broker

UTC = dt.UTC
MIN_SIDE = 10  # a split needs this many trades on each side
MIN_LOSING_N = 15
NOISE_ATR_M15 = 0.8  # a stop closer than this many M15 ATRs sits inside the noise band
RECOVERY_SECONDS = 4 * 3600
NEWS_WINDOW = 1800  # seconds either side of a high-impact release
COST_SHARE_OF_WIN = 0.30
MFE_WRONG, MFE_ROOM = 0.3, 0.6  # WR1: the MFE bucket edges, in R
WAIT_FRESH, WAIT_F1 = 15, 60  # WR1: entry wait buckets, in minutes after the confirmation bar closed
BOOTSTRAP = 2000
MIN_SL60 = 40  # WR1: fewer settled trades than this in the SL60 regime cannot carry a verdict
GEOMETRY_SHARE = 0.40
CONFIDENCE = 0.90
BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}  # as reaction_freshness._BAR_SECONDS; unknown timeframe: M5
PIP = {"XAU": 0.1, "USDJPY": 0.01, "GBPJPY": 0.01}
CURRENCIES = {"XAU": ("USD",), "EURUSD": ("EUR", "USD"), "GBPUSD": ("GBP", "USD"), "USDJPY": ("USD", "JPY"), "GBPJPY": ("GBP", "JPY")}
FX_FIRST = {"XAU": 1}
GO_PACKAGE = {
  "key_level": "keylevel", "confluence_zone": "confluencezone", "order_block": "orderblock", "round_number": "roundnumber", "asia_range": "asiarange",
  "shock_retest": "shockretest", "flip_zone": "flipzone", "break_retest": "breakretest", "impulse_pullback": "impulsepullback", "range_scalp": "rangescalp",
  "htf_swing": "htfswing", "impulse_retrace": "impulseretrace",
}


# These strategies leave ``structure_timeframe`` out of the envelope when the structure is an M5 one (confluencezone.go, ifvg.go, shockretest.go); it is not "unknown".
M5_WHEN_OMITTED = frozenset({"confluence_zone", "ifvg", "shock_retest"})


def structure_tf_of(strategy: str, payload: dict) -> str | None:
  return payload.get("structure_timeframe") or ("M5" if strategy in M5_WHEN_OMITTED else None)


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


def mfe_r(direction: str, entry: float, stop_distance: float, m1: list[list[float]], opened: float, until: float, spread: float = 0.0) -> float | None:
  """WR1: the best move in the trade's direction from the first fill up to the minute bar that holds ``until`` (the stop, or the close), in R of ``stop_distance``.

  The bars are bid. A SELL is bought back at the ask, so ``spread`` (price units) is added to its bar lows. Bars that open after ``until`` are never read. None without bars.
  """
  if stop_distance <= 0:
    return None
  bars = [b for b in m1 if opened <= b[0] <= until]
  if not bars:
    return None
  move = (max(b[2] for b in bars) - entry) if direction == "BUY" else (entry - (min(b[3] for b in bars) + spread))
  return max(0.0, move / stop_distance)


def mfe_bucket_of(mfe: float | None, tp1_r: float | None) -> str | None:
  """WR1, for a full stop before TP1 only: wrong from the start (< 0.3R), some room (0.3-0.6R), nearly TP1 (0.6R up to TP1), beyond TP1 (a data check)."""
  if mfe is None:
    return None
  if tp1_r is not None and tp1_r > 0 and mfe >= tp1_r:
    return "beyond_tp1_r"
  return "wrong_from_start" if mfe < MFE_WRONG else "some_room" if mfe < MFE_ROOM else "nearly_tp1"


def confirmation_close(payload: dict, admission: dict | None = None, admitted_at: float | None = None) -> float | None:
  """WR1: the close of the confirmation bar, as ``reaction_freshness.confirmation_close_ts``: the confirmation bar's open time plus one bar of the source timeframe
  (the envelope's ``timeframe``; M5 when unknown), the opportunity's own creation time when the envelope has no confirmation bar. Without an envelope time, the
  published ``confirmation_age_seconds_at_publish`` taken from the moment the plan was admitted. None when neither exists."""
  confirmation = (payload.get("technical_context") or {}).get("confirmation") or {}
  opened = confirmation.get("confirmation_bar_time")
  seconds = BAR_SECONDS.get(str(payload.get("timeframe") or "").upper(), 300)
  try:
    if opened is not None:
      return float(opened) + seconds
  except (TypeError, ValueError):
    pass
  age = (admission or {}).get("confirmation_age_seconds_at_publish")
  if age is not None and admitted_at is not None:
    try:
      return float(admitted_at) - float(age)
    except (TypeError, ValueError):
      return None
  return None


def wait_bucket_of(minutes: float | None) -> str | None:
  if minutes is None:
    return None
  return "<15" if minutes < WAIT_FRESH else "15-60" if minutes <= WAIT_F1 else ">60"


def regime_of(opened: float, f1_from: float | None, sl60_from: float | None) -> str | None:
  """WR1: ``sl60`` from the SL60 deploy on, ``f1`` from the F1 deploy to before it, ``pre_f1`` before; both boundaries belong to the later regime."""
  if f1_from is None or sl60_from is None:
    return None
  return "sl60" if opened >= sl60_from else "f1" if opened >= f1_from else "pre_f1"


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


def depth_pips(direction: str, fill: float, low: float | None, high: float | None, pip: float) -> float | None:
  """REG1: pips from the zone's shallow edge (the one price reaches first: the high for a BUY, the low for a SELL) to the fill; negative is a fill short of the zone."""
  if low is None or high is None:
    return None
  return ((high - fill) if direction == "BUY" else (fill - low)) / pip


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
  # WR1
  mfe_before_stop_r: float | None = None
  tp1_r: float | None = None
  mfe_bucket: str | None = None
  entry_wait_min: float | None = None
  entry_wait_bucket: str | None = None
  regime: str | None = None
  stamped_wait_min: float | None = None
  # REG1
  opportunity_id: str | None = None
  opportunity_at: float | None = None
  depth_pips: float | None = None
  tp1_hit: bool = False
  sl60_case: str | None = None


PATHS = ("stop_before_tp1", "tp1_then_stop", "tp2_plus_then_stop", "all_targets", "closed_at_market")


def exit_path(plan: dict) -> str:
  """Full stop before TP1 / break-even after TP1 / TP2+ / all targets, from the broker's own closing orders (``par1_broker`` classified them)."""
  outcome = plan["outcome"]
  if outcome == "stop":
    return "stop_before_tp1"
  if outcome == "tp_then_stop":
    return "tp2_plus_then_stop" if plan.get("targets_booked", 1) >= 2 else "tp1_then_stop"
  return "all_targets" if outcome == "all_targets" else "closed_at_market"


def build_trade(plan: dict, book: dict, bars: dict[str, list[list[float]]], events: list[tuple[float, str]],
                f1_from: float | None = None, sl60_from: float | None = None) -> Trade:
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
    structure_tf=structure_tf_of(str(book.get("strategy") or ""), payload), version=book.get("config_fingerprint"),
  )
  trade.trend = trend_alignment(direction, context.get("higher_timeframes"))
  trade.opportunity_id = payload.get("id") or book.get("opportunity_id")
  trade.opportunity_at = payload.get("created_at")
  trade.depth_pips = depth_pips(direction, fill, zone.get("low"), zone.get("high"), pip)
  trade.tp1_hit = plan.get("targets_booked", 0) >= 1 or trade.path in ("tp1_then_stop", "tp2_plus_then_stop", "all_targets")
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
  trade.regime = regime_of(plan["opened"], f1_from, sl60_from)
  if stop_distance:
    spread_for_mfe = (book.get("spot_spread_pips") or 0.0) * pip if direction == "SELL" else 0.0
    trade.mfe_before_stop_r = mfe_r(direction, fill, stop_distance, bars.get("M1", []), plan["opened"], plan["closed"], spread_for_mfe)
    tp1 = book.get("tp1")
    trade.tp1_r = abs(float(tp1) - fill) / stop_distance if tp1 is not None else None
    if trade.path == "stop_before_tp1":
      trade.mfe_bucket = mfe_bucket_of(trade.mfe_before_stop_r, trade.tp1_r)
  admission = book.get("admission") or {}
  admission = json.loads(admission) if isinstance(admission, str) else admission
  trade.sl60_case = admission.get("sl60_case")
  close = confirmation_close(payload, admission, book.get("admitted_at"))
  if close is not None:
    trade.entry_wait_min = (plan["opened"] - close) / 60.0
    trade.entry_wait_bucket = wait_bucket_of(trade.entry_wait_min)
  if book.get("stamped_wait_s") is not None:
    trade.stamped_wait_min = float(book["stamped_wait_s"]) / 60.0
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


FACTORS = ("trend", "session", "weekday", "news", "entry_location", "value_zone", "pattern", "noise_stop", "structure_tf", "mfe_bucket", "entry_wait_bucket")
# Known only once the trade has lost (noise_stop and mfe_bucket exist for full stops only): they describe the losers, they cannot be a filter at entry.
POST_HOC = frozenset({"noise_stop", "mfe_bucket"})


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
  "mfe_bucket": ("an outcome, not an entry condition: read it as geometry", None, ("algo-bot/app/autotrade/execution_policy.py", "_instrument_fixed_targeting")),
  "entry_wait_bucket": ("shorten the entry window after the confirmation bar", None, ("algo-bot/app/autotrade/reaction_freshness.py", "deadline_ts")),
}
GEOMETRY_OWNERS = (("algo-bot/app/autotrade/execution_policy.py", "_instrument_fixed_targeting"), ("algo-bot/app/autotrade/risk_capped_entry.py", "refine_entry_zone"))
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


# -------------------------------------------------------------------------------------------------------------------------------------- WR1

def is_win(t: Trade) -> bool:
  return t.net_usd > 0  # as ``summarize``: TP1 then break-even is a win


def win_pct(trades: list[Trade]) -> float:
  return 100.0 * sum(map(is_win, trades)) / len(trades) if trades else 0.0


def tp1_hit_pct(trades: list[Trade]) -> float:
  """The share of trades with any target booked."""
  return 100.0 * sum(t.path in ("tp1_then_stop", "tp2_plus_then_stop", "all_targets") for t in trades) / len(trades) if trades else 0.0


def by_day(trades: list[Trade]) -> list[list[Trade]]:
  """The trades grouped by trading day (21:00 UTC roll, as ``par1_broker``), so a resample keeps one day's trades together."""
  days: dict = defaultdict(list)
  for t in trades:
    days[par1_broker.trading_day(t.opened)].append(t)
  return [days[day] for day in sorted(days)]


def day_bootstrap(trades: list[Trade], statistic, resamples: int = BOOTSTRAP, seed: int = 20261218) -> tuple[float, float] | None:
  """The ``CONFIDENCE`` interval of ``statistic`` over resampled trading days; a resample the statistic cannot be computed on is skipped. None with under two days."""
  days = by_day(trades)
  if len(days) < 2:
    return None
  rng = random.Random(seed)
  values = []
  for _ in range(resamples):
    value = statistic([t for _ in days for t in days[rng.randrange(len(days))]])
    if value is not None:
      values.append(value)
  if len(values) < resamples / 2:
    return None
  values.sort()
  tail = (1.0 - CONFIDENCE) / 2.0
  return values[int(tail * (len(values) - 1))], values[round((1.0 - tail) * (len(values) - 1))]


def mean_r(trades: list[Trade]) -> float | None:
  """Expectancy: the mean R of the trades that have one; None without any."""
  rs = [t.r for t in trades if t.r is not None]
  return sum(rs) / len(rs) if rs else None


def difference_of(factor: str, value):
  """``mean R of the trades with factor = value`` minus ``mean R of the rest``, as a statistic of a list of trades."""
  def statistic(trades: list[Trade]) -> float | None:
    inside = mean_r([t for t in trades if getattr(t, factor) == value])
    outside = mean_r([t for t in trades if getattr(t, factor) != value])
    return None if inside is None or outside is None else inside - outside
  return statistic


def ci_text(ci: tuple[float, float] | None) -> str:
  return "n/a (under 2 days)" if ci is None else f"{ci[0]:+.3f} .. {ci[1]:+.3f}"


def halves(trades: list[Trade]) -> tuple[list[Trade], list[Trade]]:
  """The trades split by date into a first and a second half, on the trading-day boundary that balances them best (a day is never split)."""
  days = by_day(trades)
  if len(days) < 2:
    return trades, []
  cut = min(range(1, len(days)), key=lambda i: abs(sum(map(len, days[:i])) - len(trades) / 2.0))
  return [t for day in days[:cut] for t in day], [t for day in days[cut:] for t in day]


def filter_candidates(trades: list[Trade]) -> list[dict]:
  """Every value of every factor known at entry, against the four conditions of the pre-registered rule. Only a value whose trades did worse can be removed."""
  scored = [t for t in trades if t.r is not None]
  first, second = halves(scored)
  overall = mean_r(scored)
  found = []
  for factor in FACTORS:
    if factor in POST_HOC:
      continue
    for value in sorted({getattr(t, factor) for t in scored if getattr(t, factor) is not None}, key=str):
      inside = [t for t in scored if getattr(t, factor) == value]
      outside = [t for t in scored if getattr(t, factor) != value]
      if len(inside) < MIN_SIDE or len(outside) < MIN_SIDE:
        continue
      statistic = difference_of(factor, value)
      gap, ci = statistic(scored), day_bootstrap(scored, statistic)
      parts = [statistic(first), statistic(second)]
      conditions = {
        "10 a side": True,
        "CI excludes 0": ci is not None and (ci[0] > 0 or ci[1] < 0),
        "same sign in both halves": all(part is not None and part * gap > 0 for part in parts),
        "removal raises expectancy": gap < 0 and mean_r(outside) > overall,
      }
      found.append({"factor": factor, "value": value, "n": len(inside), "rest_n": len(outside), "gap": gap, "ci": ci, "conditions": conditions,
                    "passes": all(conditions.values()), "expectancy_after": mean_r(outside), "expectancy_before": overall,
                    "win_after": win_pct(outside), "win_before": win_pct(scored)})
  return found


def date_at_rate(n: int, since: float, as_of: float, target: int = MIN_SL60) -> tuple[float | None, dt.date | None]:
  """Trades per trading weekday since ``since``, and the date the count reaches ``target`` at that rate; (None, None) with no trades or no time."""
  day, last = dt.datetime.fromtimestamp(since, UTC), dt.datetime.fromtimestamp(as_of, UTC)
  elapsed = 0.0
  while day < last:
    step = min(last, (day + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0))
    elapsed += (step - day).total_seconds() / 86400 if day.weekday() < 5 else 0.0
    day = step
  if n <= 0 or elapsed <= 0:
    return None, None
  rate, remaining, date = n / elapsed, (target - n) / (n / elapsed), last.date()
  while remaining > 0:
    date += dt.timedelta(days=1)
    remaining -= 1 if date.weekday() < 5 else 0
  return rate, date


def losers_of(trades: list[Trade]) -> list[Trade]:
  return [t for t in trades if not is_win(t)]


def decide(sl60: list[Trade], sl60_from: float, as_of: float, repo: Path | None) -> list[str]:
  """The pre-registered rule. One verdict line first; precedence INSUFFICIENT, FILTER, GEOMETRY, else no filter."""
  scored = [t for t in sl60 if t.r is not None]
  if len(scored) < MIN_SL60:
    rate, date = date_at_rate(len(scored), sl60_from, as_of)
    when = f"at {rate:.1f} settled trades per weekday it reaches {MIN_SL60} on {date}" if rate else "no settled trade yet, so no date can be given"
    return [f"**INSUFFICIENT: n={len(scored)}** (the `sl60` regime needs {MIN_SL60} settled trades; {when})."]
  passing = sorted((c for c in filter_candidates(scored) if c["passes"]), key=lambda c: -(c["expectancy_after"] - c["expectancy_before"]))
  losers = losers_of(scored)
  nearly = sum(t.mfe_bucket == "nearly_tp1" for t in losers)
  share = nearly / len(losers) if losers else 0.0
  geometry = losers and share >= GEOMETRY_SHARE
  owners = " and ".join(locate(repo, "", None, owner) for owner in GEOMETRY_OWNERS)
  lines = []
  if passing:
    for index, c in enumerate(passing):
      _, pattern, algo = CHANGES[c["factor"]]
      lead = "**FILTER: " if index == 0 else "Also passes all four: **"
      lines.append(f"{lead}{c['factor']}={c['value']}** ({c['n']} trades; expectancy {c['expectancy_before']:+.3f}R -> {c['expectancy_after']:+.3f}R without them, "
                   f"win {c['win_before']:.0f}% -> {c['win_after']:.0f}%; difference CI {ci_text(c['ci'])}) -> {locate(repo, '', pattern, algo)}. Not implemented.")
    if geometry:
      lines.append(f"Geometry condition also holds: nearly_tp1 is {100 * share:.0f}% of the losers -> {owners}.")
  elif geometry:
    lines.append(f"**GEOMETRY**: nearly_tp1 is {nearly} of {len(losers)} `sl60` losers ({100 * share:.0f}%, rule >= {int(100 * GEOMETRY_SHARE)}%) -> {owners}. Not implemented.")
  else:
    lines.append(f"**NO FILTER**: n={len(scored)}; no factor value passes all four conditions and nearly_tp1 is {100 * share:.0f}% of the losers (under {int(100 * GEOMETRY_SHARE)}%).")
  return lines


def redis_values(text: str) -> list[str]:
  """The ``late_fill`` and ``entry_wait_seconds`` hashes out of the ``HGETALL`` text: ``## <key>`` then field and value on alternating lines."""
  blocks: dict[str, list[str]] = {}
  key = None
  for line in text.splitlines():
    if line.startswith("## "):
      key = line[3:].strip()
      blocks[key] = []
    elif key is not None and line.strip():
      blocks[key].append(line.strip())
  lines = []
  for name in ("late_fill", "entry_wait_seconds"):
    full = f"auto_trade:metrics:XAU:{name}"
    values = blocks.get(full)
    pairs = "; ".join(f"{field} = {value}" for field, value in zip(values[::2], values[1::2])) if values else "key absent (never incremented)"
    lines.append(f"- `{full}`: {pairs}")
  lines.append(f"- {len(blocks)} `auto_trade:metrics:XAU:*` keys read.")
  return lines


def f1_check(trades: list[Trade], f1_from: float, redis_text: str) -> list[str]:
  after = [t for t in trades if t.opened >= f1_from]
  leaks = sorted((t for t in after if t.entry_wait_bucket == ">60"), key=lambda t: t.opened)
  unknown = sum(t.entry_wait_min is None for t in after)
  both = [t for t in after if t.entry_wait_min is not None and t.stamped_wait_min is not None]
  agree = sum(abs(t.entry_wait_min - t.stamped_wait_min) <= 1.0 for t in both)
  lines = ["## 1. F1 check", "", f"**F1: {'HOLDING' if not leaks else f'LEAKING ({len(leaks)})'}**", "",
           "Redis (written since the SL60 deploy only; raw):", "", *redis_values(redis_text), "",
           (f"Trades filled after the F1 deploy: {len(after)}; entry wait over {WAIT_F1} min: {len(leaks)}; wait unknown (not checked): {unknown}. "
           f"Cross-check against the executor's own stamp (`auto_trade_fills.confirmation_age_seconds_at_fill`): {agree} of {len(both)} agree within 1 min."), ""]
  if leaks:
    lines += [table(["plan id", "strategy", "filled (UTC)", "minutes late"],
                    [[t.plan_id, t.strategy, dt.datetime.fromtimestamp(t.opened, UTC).strftime("%m-%d %H:%M"), f"{t.entry_wait_min - WAIT_F1:.1f}"] for t in leaks]), ""]
  return lines


REGIMES = ("pre_f1", "f1", "sl60")


def regime_table(trades: list[Trade]) -> list[str]:
  rows = []
  for regime in REGIMES:
    items = [t for t in trades if t.regime == regime and t.r is not None]
    if not items:
      rows.append([regime, 0, "-", "-", "-", "-", "-"])
      continue
    rows.append([regime, len(items), f"{win_pct(items):.1f}", f"{tp1_hit_pct(items):.1f}", f"{mean_r(items):+.3f}", ci_text(day_bootstrap(items, mean_r)),
                 f"{sum(t.r for t in items):+.2f}"])
  return ["## 2. Win rate and expectancy by regime", "", table(["regime", "n", "win %", "TP1-hit %", "expectancy R", "90% CI of expectancy (by day)", "net R"], rows), "",
          "Trading days per regime: " + "; ".join(f"{regime} {len(by_day([t for t in trades if t.regime == regime]))}" for regime in REGIMES) + ".", ""]


MFE_BUCKETS = ("wrong_from_start", "some_room", "nearly_tp1", "beyond_tp1_r")


def loser_sources(trades: list[Trade]) -> list[str]:
  lines = ["## 3. Where the losers come from", ""]
  for regime in REGIMES:
    losers = losers_of([t for t in trades if t.regime == regime])
    lines += [f"### {regime}: {len(losers)} losers", ""]
    if not losers:
      continue
    rows = []
    groups = [(bucket, [t for t in losers if t.mfe_bucket == bucket]) for bucket in MFE_BUCKETS]
    groups.append(("full stop, MFE not measurable", [t for t in losers if t.path == "stop_before_tp1" and t.mfe_bucket is None]))
    groups.append(("lost another way (not a full stop before TP1)", [t for t in losers if t.path != "stop_before_tp1"]))
    for bucket, items in groups:
      if items or bucket in MFE_BUCKETS:
        value = mean_r(items)
        rows.append([bucket, len(items), f"{100 * len(items) / len(losers):.0f}%", "-" if value is None else f"{value:+.2f}"])
    wrong = sum(t.mfe_bucket == "wrong_from_start" for t in losers)
    nearly = sum(t.mfe_bucket == "nearly_tp1" for t in losers)
    lines += [table(["mfe_bucket", "n", "share of losers", "mean R"], rows), "",
              f"Wrong from the start: {wrong} ({100 * wrong / len(losers):.0f}%) - filter candidates.",
              f"Nearly TP1: {nearly} ({100 * nearly / len(losers):.0f}%) - geometry candidates (TP1 placement or entry depth), not filters.", ""]
  beyond = [t for t in trades if t.mfe_bucket == "beyond_tp1_r"]
  lines += [f"Data check, full stop although price reached TP1 (fill, ladder or bar mismatch): {len(beyond)}.", ""]
  if beyond:
    lines += [table(["plan id", "regime", "strategy", "direction", "MFE R", "TP1 R"],
                    [[t.plan_id, t.regime, t.strategy, t.direction, f"{t.mfe_before_stop_r:.2f}", f"{t.tp1_r:.2f}"] for t in beyond]), ""]
  wrong = [t for t in trades if not is_win(t) and t.mfe_bucket == "wrong_from_start"]
  lines += [f"Wrong-from-the-start losers, all regimes ({len(wrong)}), counts only:", ""]
  for factor, label in (("strategy", "strategy"), ("session", "session"), ("trend", "trend"), ("pattern", "confirmation pattern")):
    counts = Counter(str(getattr(t, factor)) for t in wrong)
    rows = [[value, *[sum(str(getattr(t, factor)) == value and t.regime == regime for t in wrong) for regime in REGIMES], count] for value, count in counts.most_common()]
    lines += [table([label, *REGIMES, "all"], rows), ""]
  return lines


def factor_section(title: str, trades: list[Trade]) -> list[str]:
  scored = [t for t in trades if t.r is not None]
  lines = [f"### {title}: n {len(scored)}", ""]
  rows = []
  for f in separating_factors(scored, top=len(FACTORS)):
    inside = [t for t in scored if getattr(t, f["factor"]) == f["value"]]
    outside = [t for t in scored if getattr(t, f["factor"]) != f["value"]]
    rows.append([f["factor"] + (" (outcome)" if f["factor"] in POST_HOC else ""), f["value"], f["n"], f"{win_pct(inside):.0f}", f"{f['mean_r']:+.3f}", f["rest_n"],
                 f"{win_pct(outside):.0f}", f"{f['rest_mean_r']:+.3f}", ci_text(day_bootstrap(scored, difference_of(f["factor"], f["value"])))])
  if not rows:
    return [*lines, f"No split has {MIN_SIDE}+ trades on each side.", ""]
  return [*lines, table(["factor", "value", "n", "win %", "mean R", "rest n", "rest win %", "rest mean R", "90% CI of the mean R difference"], rows), ""]


def build_wr1_report(trades: list[Trade], unjoined: int, broker_plans: int, repo: Path | None, header: list[str], *, f1_from: float, sl60_from: float,
                     as_of: float, redis_text: str) -> str:
  sl60 = [t for t in trades if t.regime == "sl60"]
  lines = [*header, f"Broker plans in the window (all symbols): {broker_plans}; XAU joined to the books: {len(trades)}; **could not be joined: {unjoined}** "
           "(symbol unknown, left out). Without R (no stop in the broker's orders): " + f"{sum(t.r is None for t in trades)}.", ""]
  lines += f1_check(trades, f1_from, redis_text)
  lines += regime_table(trades)
  lines += loser_sources(trades)
  lines += ["## 4. What separates losers from winners on the current system", "",
            "`(outcome)` factors exist only for losing full stops: they describe the losers and are excluded from the decision rule.", ""]
  lines += factor_section("`sl60` only", sl60)
  lines += factor_section("`f1` + `sl60` pooled", [t for t in trades if t.regime in ("f1", "sl60")])
  counts = Counter(t.entry_wait_bucket or "unknown" for t in trades)
  lines += ["Entry wait, all regimes: " + "; ".join(f"{bucket} {counts[bucket]}" for bucket in ("<15", "15-60", ">60", "unknown") if counts[bucket]) + ".", ""]
  lines += ["## 5. Verdict (pre-registered rule)", "", *decide(sl60, sl60_from, as_of, repo), "",
            ("Caution: about 10 factors with several values each are tested at the 90% level, so about one false FILTER is expected by chance. "
            "A verdict names the change; nothing is implemented."), ""]
  return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------------------------------------------------------------- database

async def read_books(db_url: str, start: int, end: int) -> dict:
  """The only database access of the study: SELECTs, inside a read-only transaction, on a connection that is read-only by setting."""
  import asyncpg

  connection = await asyncpg.connect(db_url, server_settings={"default_transaction_read_only": "on", "application_name": "fxr1_loss_attribution"})
  try:
    async with connection.transaction():
      await connection.execute("SET TRANSACTION READ ONLY")
      books = await connection.fetch(
        "SELECT r.group_id, s.opportunity_id, r.symbol, r.closed_at, r.net_r, r.net_usd, r.exit_source, r.stop_slippage_pips, r.commission_usd, o.strategy, "
        "s.spot_spread_pips, s.config_fingerprint, s.technical_targets_pips::text AS targets, s.plan::text AS plan, o.creation_envelope::text AS envelope, "
        "s.admission::text AS admission, s.admitted_at, "
        "(SELECT max(f.confirmation_age_seconds_at_fill) FROM auto_trade_fills f WHERE f.group_id = r.group_id) AS stamped_wait_s "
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


def assemble(broker_plans: list[dict], books: list[dict], bars_by_symbol: dict[str, dict], events: list[tuple[float, str]],
             symbol: str | None = None, f1_from: float | None = None, sl60_from: float | None = None) -> tuple[list[Trade], int]:
  by_id = {row["group_id"]: row for row in books}
  trades, unjoined = [], 0
  for plan in broker_plans:
    if plan["lane"] not in ("go", "auto"):
      continue
    book = by_id.get(plan["plan_id"])
    if book is None or not book.get("strategy"):
      unjoined += 1
      continue
    if symbol and str(book["symbol"]).upper() != symbol.upper():
      continue
    book = {**book, "tp1": first_target(book.get("plan")), "envelope": book.get("envelope")}
    trades.append(build_trade(plan, book, bars_by_symbol.get(str(book["symbol"]).upper(), {}), events, f1_from, sl60_from))
  return trades, unjoined


# ------------------------------------------------------------------------------------------------------------------------------------------ REG1

ZONE_FAMILY = ("supply", "demand", "order_block", "fvg")
MATH1_STRATEGIES = ("confluence_zone", "supply", "demand", "order_block", "fvg", "ifvg", "crt", "break_retest", "round_number", "asia_range", "shock_retest",
                    "range_scalp", "impulse_retrace", "htf_swing")
REG1_MIN_ONLY, REG1_GAP_R, REG1_MIN_CASE_B, REG1_TARGET_N = 8, 0.3, 10, 40
MATCH_SECONDS = 3600  # two variants' plans are the same setup when strategy and direction agree, the zones overlap and they were created within one F1 window
LIVE_MATCH_SECONDS = 300
PRICE_TICK = {"XAU": 0.01, "USDJPY": 0.001, "GBPJPY": 0.001, "EURUSD": 0.00001, "GBPUSD": 0.00001}
XAU_MODEL_SPREAD = 0.4  # PAR1c's calibrated XAU spread; the other symbols take the books' median spread at publication
RISK_WEIGHT = 0.333  # PAR1c's calibrated RISK leg share


@dataclass
class Sim:
  """One replayed plan of one variant, filled (or not) by ``par1_model``."""
  symbol: str
  strategy: str
  direction: str
  opportunity_id: str
  opportunity_at: float
  created: float
  low: float
  high: float
  filled: bool
  r: float | None


def read_jsonl(path: Path) -> list[dict]:
  return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def envelope_payloads(path: Path) -> dict[str, dict]:
  return {row["payload"]["id"]: row["payload"] for row in read_jsonl(path)}


def simulate_plans(plans: list[dict], payloads: dict[str, dict], m1: list[list[float]], symbol: str, spread: float) -> list[Sim]:
  import par1_model

  par1_model.TICK, par1_model.PIP = PRICE_TICK[symbol], pip_of(symbol)
  params = par1_model.Params(spread=spread, delay=0, tp_first=False, risk_weight=RISK_WEIGHT, risk_since=10**12)  # a plan's declared RISK leg only
  times = [b[0] for b in m1]
  out = []
  for plan in plans:
    if plan.get("kind") != "plan":
      continue
    payload = payloads[plan["go_opportunity_id"]]
    run = par1_model.simulate(par1_model.spec_from_plan(plan), m1, params, times)
    out.append(Sim(
      symbol=symbol, strategy=plan["go_strategy"], direction=plan["analysis"]["direction"], opportunity_id=plan["go_opportunity_id"],
      opportunity_at=float(payload["created_at"]), created=float(plan["created_at"]), low=float(payload["entry"]["low"]), high=float(payload["entry"]["high"]),
      filled=run.filled, r=run.r if run.filled else None,
    ))
  return out


def match_plans(left: list[Sim], right: list[Sim]) -> tuple[list[tuple[Sim, Sim]], list[Sim], list[Sim]]:
  """Filled plans of two variants paired one to one, nearest in time first. Returns (pairs, only left, only right)."""
  a, b = [x for x in left if x.filled], [x for x in right if x.filled]
  candidates = sorted(
    (abs(x.opportunity_at - y.opportunity_at), i, j) for i, x in enumerate(a) for j, y in enumerate(b)
    if (x.symbol, x.strategy, x.direction) == (y.symbol, y.strategy, y.direction) and abs(x.opportunity_at - y.opportunity_at) <= MATCH_SECONDS
    and x.low <= y.high and y.low <= x.high
  )
  used_a, used_b, pairs = set(), set(), []
  for _, i, j in candidates:
    if i not in used_a and j not in used_b:
      used_a.add(i)
      used_b.add(j)
      pairs.append((a[i], b[j]))
  return pairs, [x for i, x in enumerate(a) if i not in used_a], [y for j, y in enumerate(b) if j not in used_b]


def live_of(sim: Sim, live: list[Trade]) -> Trade | None:
  """The broker trade of a replayed plan: the same opportunity id, else the same symbol, strategy and direction within one M5 bar."""
  for t in live:
    if t.opportunity_id == sim.opportunity_id:
      return t
  near = [t for t in live if (t.symbol, t.strategy, t.direction) == (sim.symbol, sim.strategy, sim.direction) and t.opportunity_at is not None
          and abs(t.opportunity_at - sim.opportunity_at) <= LIVE_MATCH_SECONDS]
  return min(near, key=lambda t: abs(t.opportunity_at - sim.opportunity_at)) if near else None


def revert_verdict(only_i: list[Sim], only_other: list[Sim], live_before: list[Trade], live_after: list[Trade]) -> bool:
  """The pre-registered rule: at least 8 trades only master took, their mean R more than 0.3R below the mean R of the trades taken instead, and the live after-window
  agreeing in sign (its mean R below the live before-window's)."""
  if len(only_i) < REG1_MIN_ONLY or not only_other:
    return False
  if not mean(s.r for s in only_i) < mean(s.r for s in only_other) - REG1_GAP_R:
    return False
  before, after = mean_r(live_before), mean_r(live_after)
  return before is not None and after is not None and after < before


def sl60_verdict(case_a: list[Trade], case_b: list[Trade]) -> bool:
  a, b = mean_r(case_a), mean_r(case_b)
  return len(case_b) >= REG1_MIN_CASE_B and a is not None and b is not None and b < a - REG1_GAP_R


def open_days(start: float, end: float) -> float:
  """Days the market was open in the window: the weekend (Friday 22:00 to Sunday 22:00 UTC) is left out."""
  total, t = 0.0, start
  while t < end:
    step = min(3600 - t % 3600, end - t)
    moment = dt.datetime.fromtimestamp(t, UTC)
    day, hour = moment.weekday(), moment.hour
    if not (day == 5 or (day == 4 and hour >= 22) or (day == 6 and hour < 22)):
      total += step
    t += step
  return total / 86400


def date_of_target(n: int, days: float, as_of: float, target: int = REG1_TARGET_N) -> str:
  if n >= target:
    return "reached"
  if not n or not days:
    return "never at this rate (no trades)"
  left = math.ceil((target - n) * days / n)
  day = dt.datetime.fromtimestamp(as_of, UTC).date()
  while left > 0:
    day += dt.timedelta(days=1)
    if day.weekday() < 5:
      left -= 1
  return day.isoformat()


def fmt_r(value: float | None) -> str:
  return "-" if value is None else f"{value:+.3f}"


def median_or_none(values: list[float]) -> float | None:
  return statistics.median(values) if values else None


def quartiles(values: list[float]) -> str:
  if not values:
    return "n=0"
  ordered = sorted(values)
  at = lambda q: ordered[round(q * (len(ordered) - 1))]
  return f"n={len(ordered)}, {at(0.25):.1f} / {at(0.5):.1f} / {at(0.75):.1f}"


def window_row(label: list[str], trades: list[Trade], days: float) -> list:
  if not trades:
    return [*label, 0, "-", "-", "-", "-", "-", "0.00", "-"]
  interval = day_bootstrap(trades, mean_r)
  depth = median_or_none([t.depth_pips for t in trades if t.depth_pips is not None])
  return [
    *label, len(trades), f"{100 * sum(t.net_usd > 0 for t in trades) / len(trades):.0f}%", f"{100 * sum(t.tp1_hit for t in trades) / len(trades):.0f}%",
    fmt_r(mean_r(trades)), "-" if interval is None else f"{interval[0]:+.2f} .. {interval[1]:+.2f}", f"{sum(t.net_usd for t in trades):+.2f}",
    f"{len(trades) / days:.2f}" if days else "-", "-" if depth is None else f"{depth:.1f}",
  ]


def median_spread(books: list[dict], symbol: str) -> float:
  if symbol == "XAU":
    return XAU_MODEL_SPREAD
  seen = [float(b["spot_spread_pips"]) for b in books if str(b.get("symbol")).upper() == symbol and b.get("spot_spread_pips") is not None]
  return (median_or_none(seen) or 0.0) * pip_of(symbol)


def counterfactual_section(sims: dict[str, list[Sim]], live: list[Trade], since: float, live_before: list[Trade], live_after: list[Trade]) -> tuple[list[str], list[tuple]]:
  """Plans and fills per strategy x symbol in each variant for plans created from ``since``, and the (i)-only against taken-instead comparisons."""
  chosen = {v: [s for s in rows if s.created >= since] for v, rows in sims.items()}
  keys = sorted({(s.strategy, s.symbol) for rows in chosen.values() for s in rows})
  counts, compare, verdict_rows = [], [], []
  for strategy, symbol in keys:
    of = lambda rows: [s for s in rows if (s.strategy, s.symbol) == (strategy, symbol)]  # noqa: B023
    cell = [strategy, symbol]
    for v in ("i", "ii", "iii"):
      rows = of(chosen[v])
      filled = [s.r for s in rows if s.filled]
      cell += [len(rows), len(filled), fmt_r(mean(filled) if filled else None)]
    counts.append(cell)
    if strategy not in MATH1_STRATEGIES:
      continue
    other = "ii" if strategy in ZONE_FAMILY else "iii"
    for variant in sorted({"ii", "iii"} if strategy in ZONE_FAMILY else {"iii"}):
      pairs, only_i, only_v = match_plans(of(chosen["i"]), of(chosen[variant]))
      real = [t for t in (live_of(s, live) for s in only_i) if t is not None]
      compare.append([
        strategy, symbol, f"(i) vs ({variant})", len(only_i), fmt_r(mean(s.r for s in only_i) if only_i else None),
        f"{len(real)}: {fmt_r(mean_r(real))}", len(only_v), fmt_r(mean(s.r for s in only_v) if only_v else None),
        len(pairs), fmt_r(mean(a.r for a, _ in pairs) if pairs else None), fmt_r(mean(b.r for _, b in pairs) if pairs else None),
      ])
      if variant == other:
        before = [t for t in live_before if (t.strategy, t.symbol) == (strategy, symbol)]
        after = [t for t in live_after if (t.strategy, t.symbol) == (strategy, symbol)]
        verdict_rows.append((strategy, symbol, revert_verdict(only_i, only_v, before, after), len(only_i), mean(s.r for s in only_i) if only_i else None,
                             len(only_v), mean(s.r for s in only_v) if only_v else None, len(after)))
  lines = [
    "Plans / fills / mean model R of the fills. (i) master, (ii) the four zone strategies' width back to the fixed price, (iii) all of MATH1 reverted.", "",
    table(["strategy", "symbol", "(i) plans", "fills", "R", "(ii) plans", "fills", "R", "(iii) plans", "fills", "R"], counts), "",
    "Only (i) took = MATH1 added it; only the other took = MATH1 removed it; both = the same setup filled in the two variants.", "",
    table(["strategy", "symbol", "pair", "only (i)", "R", "of these really traded: n, live R", "only other", "R", "both", "R in (i)", "R in other"], compare), "",
  ]
  return lines, verdict_rows


def build_reg1_report(live: list[Trade], unjoined: int, books: list[dict], sims: dict[str, list[Sim]], widths: list[list], detected: set[str], times: dict[str, str], math1: float,
                      sl60: float, risk: float, start: float, end: float, redis_text: str) -> str:
  before = [t for t in live if start <= t.opened < math1]
  after = [t for t in live if t.opened >= math1]
  days_before, days_after = open_days(start, math1), open_days(math1, end)
  header = ["strategy", "symbol", "window", "n", "win", "TP1 hit", "mean R", "90% CI (days)", "net $", "trades/day", "median depth (pips)"]
  rows = []
  for strategy, symbol in sorted({(t.strategy, t.symbol) for t in before + after}):
    for name, trades, days in (("before", before, days_before), ("after", after, days_after)):
      rows.append(window_row([strategy, symbol, name], [t for t in trades if (t.strategy, t.symbol) == (strategy, symbol)], days))
  for label, members in (("**zone family**", ZONE_FAMILY), ("**everything else**", None), ("**all**", ())):
    for name, trades, days in (("before", before, days_before), ("after", after, days_after)):
      chosen = [t for t in trades if (t.strategy in members if members else (t.strategy not in ZONE_FAMILY) if members is None else True)]
      rows.append(window_row([label, "all", name], chosen, days))

  unstamped = [t for t in live if t.r is None]
  lines = [
    "# REG1: did the 17 Dec deploy (MATH1, SL60, XAU 4%) make the strategies worse?", "",
    f"Deploys (end of the `Build & Deploy` run): MATH1 {times['math1']} UTC, SL60 {times['sl60']} UTC, XAU auto risk {times['risk']} UTC.",
    f"Before = first fill {times['start']} -> MATH1 ({days_before:.1f} open days, {len(before)} trades); after = MATH1 -> {times['end']} ({days_after:.1f} open days, {len(after)} trades).",
    f"Broker plans that could not be joined to the books: {unjoined}. Trades without an R: {len(unstamped)}. R is broker money over money at risk, lanes `auto` and `go`.", "",
    "## Live, before against after", "", table(header, rows), "",
  ]

  cf_lines, verdict_rows = counterfactual_section(sims, live, math1, before, after)
  matched = sum(any(live_of(s, [t]) for s in sims["i"] if s.filled and s.created >= math1) for t in after)
  lines += [
    "## Counterfactual on the after window (the pre-registered one)", "",
    (f"Replay check: replay (i) detected the opportunity of {sum(t.opportunity_id in detected for t in after)} of the {len(after)} live after-window trades and built a "
     f"filled plan for {matched} of them (the offline Algo Bot path has no positions, no GATE1 day brake and an empty zone book). The fill model is PAR1c's, which "
     "**failed its hold-out** (73% same win/loss against the 85% needed): read these R values as a comparison of configs under one model, not as money."), "", *cf_lines,
    "## Zone width, (i) against (ii), pips: n, quartile 1 / median / quartile 3 (published entry band)", "", table(["strategy", "symbol", "window", "(i)", "(ii)"], widths), "",
  ]
  zone_only = []
  for strategy in ZONE_FAMILY:
    a = [s for s in sims["i"] if s.strategy == strategy]
    b = [s for s in sims["ii"] if s.strategy == strategy]
    pairs, only_i, only_ii = match_plans(a, b)
    zone_only.append([strategy, len(only_i), fmt_r(mean(s.r for s in only_i) if only_i else None), len(only_ii), fmt_r(mean(s.r for s in only_ii) if only_ii else None),
                      len(pairs), fmt_r(mean(x.r for x, _ in pairs) if pairs else None), fmt_r(mean(y.r for _, y in pairs) if pairs else None)])
  lines += [
    "## Exploratory, NOT part of the rule: the same (i) against (ii) over the whole study window, all symbols", "",
    f"Plans created from {times['start']}: the width formula applied to bars from before it was live. More trades, so it shows the direction of the effect.", "",
    table(["strategy", "only (i)", "R", "only (ii)", "R", "both", "R in (i)", "R in (ii)"], zone_only), "",
  ]

  cases = redis_hash(redis_text, "auto_trade:metrics:XAU:sl60_geometry")
  counts = Counter()
  for name, value in cases.items():
    counts[dict(part.split("=", 1) for part in name.split(":") if "=" in part).get("case", "?")] += int(value)
  xau = [t for t in after if t.symbol == "XAU" and t.opened >= sl60]
  by_case = {c: [t for t in xau if t.sl60_case == c] for c in "abcd"}
  late = sum(int(v) for v in redis_hash(redis_text, "auto_trade:metrics:XAU:late_fill").values())
  waits = redis_hash(redis_text, "auto_trade:metrics:XAU:entry_wait_seconds")
  wait_rows = [[name.split("=", 1)[1].rsplit(":", 1)[0], waits[name], f"{int(waits[name.replace(':count', ':sum')]) / int(waits[name]) / 60:.1f}"]
               for name in sorted(waits) if name.endswith(":count")]
  hurts = sl60_verdict(by_case["a"], by_case["b"])
  lines += [
    "## SL60 (XAU)", "",
    "Plans built by geometry case (counter `sl60_geometry`): " + ", ".join(f"{c}={counts.get(c, 0)}" for c in "abcd") + ".",
    f"Live XAU trades after SL60: {len(xau)}; by case: " + ", ".join(f"{c}: n={len(by_case[c])}, mean R {fmt_r(mean_r(by_case[c]))}" for c in "abcd") +
    f"; no case recorded: {sum(t.sl60_case is None for t in xau)}.",
    f"`late_fill` = {late} (must be 0).", "", table(["strategy", "fills", "mean entry wait, minutes"], wait_rows), "",
  ]

  four = [t for t in after if t.symbol == "XAU" and t.opened >= risk]
  net = sum(t.net_usd for t in four)
  lines += [
    "## Risk check: 4% against 2% (money, not a strategy result)", "",
    (f"XAU auto trades first filled after the 4% deploy: {len(four)}. At their real size: {net:+.2f} $. At half size (the 2% of before, ignoring lot rounding): "
     f"{net / 2:+.2f} $. The risk change moved the window by {net / 2:+.2f} $."), "",
    "## Verdicts", "",
  ]
  flagged = [row for row in verdict_rows if row[2]]
  for strategy, symbol, _, n_i, r_i, n_o, r_o, n_after in flagged:
    lines.append(f"- **MATH1-REVERT-KEYS: {strategy}** ({symbol}): only (i) n={n_i} at {fmt_r(r_i)}R against only-other n={n_o} at {fmt_r(r_o)}R; live after n={n_after}.")
  if hurts:
    lines.append(f"- **SL60-CASE-B: hurts**: case b n={len(by_case['b'])} at {fmt_r(mean_r(by_case['b']))}R against case a {fmt_r(mean_r(by_case['a']))}R. SL60 is not changed.")
  if not flagged and not hurts:
    lines.append("- **NO-REGRESSION** by the pre-registered rule. This is not evidence that nothing got worse: the rule's sample sizes were not reached.")
  largest = max((row[3] for row in verdict_rows), default=0)
  lines += [
    f"- Largest \"only (i)\" cell: n={largest} (rule needs {REG1_MIN_ONLY}). Live case-b trades: {len(by_case['b'])} (rule needs {REG1_MIN_CASE_B}), case a: {len(by_case['a'])}.",
    (f"- About {len({r[0] for r in verdict_rows})} strategies x {len({r[1] for r in verdict_rows})} symbols of cells are tested: expect one or two false flags at these thresholds. "
     "A `MATH1-REVERT-KEYS` needs the counterfactual and the live after-window to agree in sign."), "",
  ]
  rate_rows = []
  for strategy in sorted({t.strategy for t in before + after}):
    n = sum(t.strategy == strategy for t in after)
    rate_rows.append([strategy, n, f"{n / days_after:.2f}" if days_after else "-", date_of_target(n, days_after, end)])
  lines += [f"After-window n per strategy and the date the current rate reaches {REG1_TARGET_N} trades:", "",
            table(["strategy", "after n", "trades per open day", f"{REG1_TARGET_N} trades on"], rate_rows), ""]
  return "\n".join(lines)


def redis_hash(text: str, key: str) -> dict[str, str]:
  """One hash out of the ``## <key>`` / field / value text; empty when the key is not there (a counter never incremented)."""
  out, inside, field_name = {}, False, None
  for line in text.splitlines():
    if line.startswith("## "):
      inside, field_name = line[3:].strip() == key, None
    elif inside and line:
      if field_name is None:
        field_name = line
      else:
        out[field_name], field_name = line, None
  return out


def load_variants(folder: Path, bars_by_symbol: dict[str, dict], books: list[dict], math1: float) -> tuple[dict[str, list[Sim]], list[list], set[str]]:
  """The three variants' simulated plans, the zone-width rows of (i) against (ii), and the opportunity ids replay (i) detected."""
  sims: dict[str, list[Sim]] = {"i": [], "ii": [], "iii": []}
  widths: dict[tuple, dict[str, list[float]]] = defaultdict(lambda: {"i": [], "ii": []})
  detected: set[str] = set()
  for variant in sims:
    for symbol, bars in sorted(bars_by_symbol.items()):
      payloads = envelope_payloads(folder / f"{variant}-{symbol}.env.jsonl")
      plans = read_jsonl(folder / f"{variant}-{symbol}.plans.jsonl")
      if variant == "i":
        detected |= set(payloads)
      sims[variant] += simulate_plans(plans, payloads, bars["M1"], symbol, median_spread(books, symbol))
      if variant == "iii":
        continue
      for payload in payloads.values():
        if payload["strategy"] in ZONE_FAMILY:
          width = (float(payload["entry"]["high"]) - float(payload["entry"]["low"])) / pip_of(symbol)
          widths[(payload["strategy"], symbol, "after MATH1" if payload["created_at"] >= math1 else "before")][variant].append(width)
  rows = [[*key, quartiles(value["i"]), quartiles(value["ii"])] for key, value in sorted(widths.items())]
  return sims, rows, detected


# ---------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  def trade(i, strategy="key_level", symbol="EURUSD", r=-1.0, **extra) -> Trade:
    base = {"plan_id": f"v8:{i}", "symbol": symbol, "strategy": strategy, "direction": "BUY", "opened": 1_800_000_000 + i * 3600, "closed": 1_800_000_900 + i * 3600,
                "net_usd": r * 20.0, "r": r, "path": "stop_before_tp1" if r < 0 else "all_targets", "session": "london", "weekday": "Mon", "trend": "with", "news": "quiet",
                "entry_location": "middle", "cost_usd": 2.0, "cost_r": 0.1}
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
  writing = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP|GRANT|REVOKE|COPY|VACUUM|INTO)\b", re.IGNORECASE)
  assert len(statements) == 2 and not any(writing.search(s) for s in statements)
  assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE \w+ SET|CREATE (TABLE|INDEX|VIEW)|ALTER TABLE|DROP TABLE|TRUNCATE TABLE)\b", head)
  for banned in ("redis", "socket", "urllib", "requests", "subprocess", "aiokafka", "psycopg"):
    assert not re.search(rf"^\s*(import|from)\s+{banned}\b", text, re.MULTILINE), banned
  assert len(re.findall(r"\.write_text\(|\.write_bytes\(|open\([^)]*[\"']w", head)) == 1, "the report is written in one place"
  selftest_wr1(trade)
  # REG1: depth from the shallow edge, one-to-one matching, the two verdict rules and the open-market days
  assert depth_pips("BUY", 99.0, 98.0, 100.0, 0.1) == 10.0 and depth_pips("SELL", 101.0, 100.0, 102.0, 0.1) == 10.0 and depth_pips("BUY", 101.0, 98.0, 100.0, 0.1) == -10.0

  def sim(ident: str, at: float, r: float, low: float = 100.0, high: float = 101.0, filled: bool = True) -> Sim:
    return Sim("XAU", "supply", "SELL", ident, at, at, low, high, filled, r if filled else None)

  pairs, only_a, only_b = match_plans([sim("a", 0, 1.0), sim("b", 600, -1.0), sim("c", 90_000, -1.0)], [sim("x", 300, 1.0), sim("y", 90_000, 1.0, 200.0, 201.0)])
  assert [(a.opportunity_id, b.opportunity_id) for a, b in pairs] == [("a", "x")] and [s.opportunity_id for s in only_a] == ["b", "c"] and [s.opportunity_id for s in only_b] == ["y"]
  assert match_plans([sim("a", 0, 1.0, filled=False)], [sim("x", 0, 1.0)])[1:] == ([], [sim("x", 0, 1.0)])

  def live_trade(r: float, case: str | None = None) -> Trade:
    return Trade("p", "XAU", "supply", "SELL", 0.0, 1.0, r, r, "stop_before_tp1", sl60_case=case)

  worse, better = [sim(str(i), i, -0.5) for i in range(8)], [sim("o", 0, 0.0)]
  assert revert_verdict(worse, better, [live_trade(0.2)], [live_trade(-0.2)])
  assert not revert_verdict(worse[:7], better, [live_trade(0.2)], [live_trade(-0.2)]), "fewer than 8"
  assert not revert_verdict(worse, better, [live_trade(-0.2)], [live_trade(0.2)]), "the live after-window disagrees in sign"
  assert not revert_verdict(worse, [sim("o", 0, -0.3)], [live_trade(0.2)], [live_trade(-0.2)]), "a gap under 0.3R"
  assert sl60_verdict([live_trade(0.5, "a")], [live_trade(0.0, "b")] * 10) and not sl60_verdict([live_trade(0.5, "a")], [live_trade(0.0, "b")] * 9)
  assert not sl60_verdict([], [live_trade(-1.0, "b")] * 10), "no case a to compare with"
  friday = instant("2026-12-18T00:00:00")
  assert open_days(friday, friday + 3 * 86400) == (22 + 2) / 24
  assert date_of_target(10, 2.0, friday, 40) == "2026-12-28" and date_of_target(0, 2.0, friday) == "never at this rate (no trades)"
  assert redis_hash("## k\na\n1\nb\n2\n## other\nc\n3\n", "k") == {"a": "1", "b": "2"} and redis_hash("## k\n", "missing") == {}
  print("selftest ok")


def selftest_wr1(trade) -> None:
  # MFE stops at the stop: the bar after it is never read; a SELL is bought back at the ask, so the spread comes off its move.
  m1 = [[0, 100.0, 100.2, 99.9, 100.0, 1], [60, 100.0, 100.3, 99.5, 100.0, 1], [120, 100.0, 109.0, 90.0, 100.0, 1]]
  assert round(mfe_r("BUY", 100.0, 1.0, m1, 0, 61), 3) == 0.3 and round(mfe_r("SELL", 100.0, 1.0, m1, 0, 61), 3) == 0.5
  assert round(mfe_r("SELL", 100.0, 1.0, m1, 0, 61, spread=0.3), 3) == 0.2 and mfe_r("BUY", 100.0, 1.0, [], 0, 61) is None
  # bucket edges, and a full stop after price reached TP1 is flagged
  assert [mfe_bucket_of(x, 1.0) for x in (0.0, 0.299, 0.3, 0.599, 0.6, 0.999)] == ["wrong_from_start"] * 2 + ["some_room"] * 2 + ["nearly_tp1"] * 2
  assert mfe_bucket_of(1.0, 1.0) == "beyond_tp1_r" and mfe_bucket_of(0.9, None) == "nearly_tp1" and mfe_bucket_of(None, 1.0) is None

  # an omitted structure frame is M5 for the strategies that leave it out, and unknown for the rest
  assert structure_tf_of("ifvg", {}) == "M5" and structure_tf_of("ifvg", {"structure_timeframe": "M15"}) == "M15" and structure_tf_of("round_number", {}) is None

  # entry wait from the confirmation bar's close (open + one bar of the timeframe); 61 minutes is >60 and a leak after the F1 deploy
  f1, sl60 = 1_800_000_000, 1_800_600_000
  payload = {"timeframe": "M5", "technical_context": {"confirmation": {"confirmation_bar_time": f1}}}
  assert confirmation_close(payload) == f1 + 300 and confirmation_close(payload | {"timeframe": "M15"}) == f1 + 900
  assert confirmation_close({}, {"confirmation_age_seconds_at_publish": 120}, f1 + 500) == f1 + 380 and confirmation_close({}, {}, f1) is None
  assert [wait_bucket_of(x) for x in (14.9, 15, 60, 61, None)] == ["<15", "15-60", "15-60", ">60", None]
  late = trade(1, symbol="XAU", opened=f1 + 300 + 61 * 60, entry_wait_min=61.0, entry_wait_bucket=">60")
  early = trade(2, symbol="XAU", opened=f1 - 86400, entry_wait_min=200.0, entry_wait_bucket=">60")
  text = "\n".join(f1_check([late, early], f1, ""))
  assert "F1: LEAKING (1)" in text and "v8:1" in text and "v8:2" not in text and "F1: HOLDING" in "\n".join(f1_check([early], f1, ""))
  values = "\n".join(redis_values("## auto_trade:metrics:XAU:late_fill\nstrategy=fvg\n2\n"))
  assert "strategy=fvg = 2" in values and "entry_wait_seconds`: key absent" in values

  # regime boundaries belong to the later regime
  assert [regime_of(x, f1, sl60) for x in (f1 - 1, f1, sl60 - 1, sl60)] == ["pre_f1", "f1", "f1", "sl60"] and regime_of(f1, None, None) is None

  # the decision rule
  def sample(n: int, bad: int, **extra) -> list[Trade]:  # ``bad`` counter-trend full stops among winners, spread over ten weekdays
    monday, out = monday_of(), []
    for i in range(n):
      lose = i % 2 == 0 and i // 2 < bad
      out.append(trade(i, symbol="XAU", r=-1.0 if lose else 0.8, trend="against" if lose else "with", session="london",
                       opened=monday + (i % 10 + (2 if i % 10 >= 5 else 0)) * 86400 + 12 * 3600, **(extra if lose else {})))
    return out

  assert decide(sample(39, 12), monday_of(), monday_of() + 14 * 86400, None)[0].startswith("**INSUFFICIENT: n=39**")
  verdict_lines = decide(sample(60, 15), monday_of(), monday_of() + 14 * 86400, None)
  assert verdict_lines[0].startswith("**FILTER: trend=against**") and "go_opportunity_policy.py:build_strategy_match" in verdict_lines[0], verdict_lines
  passing = [c for c in filter_candidates(sample(60, 15)) if c["passes"]]
  assert [(c["factor"], c["value"]) for c in passing] == [("trend", "against")] and all(passing[0]["conditions"].values())
  # nine on a side is never a candidate; a difference that flips in the second half is not a filter
  assert not filter_candidates(sample(60, 9))
  flipped = sample(60, 20)
  for t in halves(flipped)[1]:
    if t.trend == "against":
      t.r, t.net_usd = 2.0, 40.0
  assert not any(c["passes"] for c in filter_candidates(flipped))
  # worse on average, in both halves, but carried by one day in each half: the CI includes 0, so only that condition fails
  noisy = [trade(100 * day + i, symbol="XAU", r=(-3.0 if day in (0, 5) else 0.8) if i < 2 else 0.5, net_usd=1.0, trend="against" if i < 2 else "with",
                 session="london", opened=monday_of() + (day + (2 if day >= 5 else 0)) * 86400 + 43200) for day in range(10) for i in range(4)]
  against = next(c for c in filter_candidates(noisy) if (c["factor"], c["value"]) == ("trend", "against"))
  assert [name for name, held in against["conditions"].items() if not held] == ["CI excludes 0"], against
  # 40% of the losers nearly at TP1 and no factor that passes: GEOMETRY; under 40%: no filter
  def losers_with(nearly: int) -> list[Trade]:
    items = [trade(i, symbol="XAU", r=-1.0 if i < 20 else 0.8, trend="with", session="london", regime="sl60", opened=monday_of() + (i % 5) * 86400 + 43200,
                   mfe_bucket=("nearly_tp1" if i < nearly else "wrong_from_start") if i < 20 else None) for i in range(50)]
    return items
  assert decide(losers_with(8), monday_of(), monday_of() + 7 * 86400, None)[0].startswith("**GEOMETRY**")
  assert decide(losers_with(7), monday_of(), monday_of() + 7 * 86400, None)[0].startswith("**NO FILTER**")
  assert date_at_rate(10, monday_of(), monday_of() + 5 * 86400)[0] == 2.0

  report = build_wr1_report(losers_with(8), 0, 50, Path(__file__).resolve().parents[2], ["# WR1"], f1_from=monday_of() - 86400, sl60_from=monday_of(),
                            as_of=monday_of() + 7 * 86400, redis_text="")
  for needle in ("F1: HOLDING", "## 2. Win rate", "## 3. Where the losers", "Nearly TP1: 8 (40%)", "## 5. Verdict", "about one false FILTER"):
    assert needle in report, needle
  where = decide(losers_with(8), monday_of(), monday_of() + 7 * 86400, Path(__file__).resolve().parents[2])[0]
  for owner_path, function in GEOMETRY_OWNERS:
    assert f"{owner_path}:{function}" in where and f"def {function}(" in (Path(__file__).resolve().parents[2] / owner_path).read_text(encoding="utf-8")
  for _, _, algo in CHANGES.values():
    if algo:
      assert f"def {algo[1]}(" in (Path(__file__).resolve().parents[2] / algo[0]).read_text(encoding="utf-8"), algo


def monday_of() -> int:
  """A Monday 00:00 UTC for the selftest."""
  day = 1_800_000_000 - 1_800_000_000 % 86400
  return day - dt.datetime.fromtimestamp(day, UTC).weekday() * 86400


def report_order(trades: list[Trade]) -> str:
  return build_report(trades, unjoined=0, broker_plans=len(trades), repo=None, header=[])


def write_out(out: Path, name: str, text: str) -> None:
  out.mkdir(parents=True, exist_ok=True)
  (out / name).write_text(text, encoding="utf-8")


def instant(value: str) -> int:
  """``2026-12-09`` or ``2026-12-09T03:46:03`` (UTC unless it says otherwise), as epoch seconds."""
  parsed = dt.datetime.fromisoformat(value)
  return int((parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp())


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
  parser.add_argument("--symbol", help="study one symbol only (all by default); XAU with --f1-from and --sl60-from writes the WR1 report")
  parser.add_argument("--f1-from", help="WR1: the real F1 deploy time, UTC")
  parser.add_argument("--sl60-from", help="WR1: the real SL60 deploy time, UTC")
  parser.add_argument("--redis-metrics", help="WR1: text of HGETALL on auto_trade:metrics:XAU:* (each key on a '## <key>' line)")
  parser.add_argument("--reg1", action="store_true", help="PR-REG1: before/after the 17 Dec deploy and the counterfactual; --start is the start of the before window")
  parser.add_argument("--math1-at", help="REG1: the MATH1 deploy time, UTC")
  parser.add_argument("--sl60-at", help="REG1: the SL60 deploy time, UTC")
  parser.add_argument("--risk-at", help="REG1: the XAU 4%% deploy time, UTC")
  parser.add_argument("--plans", help="REG1: folder of <variant>-<symbol>.env.jsonl and .plans.jsonl")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not all((args.deals, args.db_url, args.out)) or not args.capture:
    sys.exit("--deals, --capture (one per symbol), --db-url and --out are required")
  wr1 = bool(args.f1_from or args.sl60_from)
  if wr1 and not (args.f1_from and args.sl60_from and args.redis_metrics and str(args.symbol).upper() == "XAU"):
    sys.exit("WR1 needs --symbol XAU, --f1-from, --sl60-from and --redis-metrics together")
  start, end = instant(args.start), instant(args.end)
  f1_from, sl60_from = (instant(args.f1_from), instant(args.sl60_from)) if wr1 else (None, None)
  broker = par1_broker.load(args.deals)
  plans = [p for p in par1_broker.plans(broker) if start <= p["closed"] < end]
  bars_by_symbol = {}
  for path in args.capture:
    capture = json.loads(Path(path).read_text(encoding="utf-8"))
    bars_by_symbol[str(capture["symbol"]).upper()] = capture["timeframes"]
  data = asyncio.run(read_books(args.db_url, start, end))
  if args.reg1:
    if not all((args.math1_at, args.sl60_at, args.risk_at, args.plans, args.redis_metrics)):
      sys.exit("REG1 needs --math1-at, --sl60-at, --risk-at, --plans and --redis-metrics")
    math1, sl60, risk = instant(args.math1_at), instant(args.sl60_at), instant(args.risk_at)
    trades, unjoined = assemble(plans, data["books"], bars_by_symbol, data["events"])
    sims, widths, detected = load_variants(Path(args.plans), bars_by_symbol, data["books"], math1)
    times = {"math1": args.math1_at, "sl60": args.sl60_at, "risk": args.risk_at, "start": args.start, "end": args.end}
    report = build_reg1_report([t for t in trades if t.opened >= start], unjoined, data["books"], sims, widths, detected, times, math1, sl60, risk, start,
                               min(end, max(b[-1][0] for b in (v["M1"] for v in bars_by_symbol.values()))), Path(args.redis_metrics).read_text(encoding="utf-8"))
    write_out(Path(args.out), "reg1.md", report)
    print(report)
    return
  trades, unjoined = assemble(plans, data["books"], bars_by_symbol, data["events"], args.symbol, f1_from, sl60_from)
  broker_plans = len([p for p in plans if p["lane"] in ("go", "auto")])
  account = "" if wr1 else f", broker account {broker['account_id']}"  # WR1's report goes into a public PR
  window_text = f"Window {args.start} -> {args.end} (UTC){account}, lanes `auto` and `go`. "
  if wr1:
    header = ["# WR1: what separates XAU winners from losers since F1 and SL60", "",
              window_text + f"Bars for: {', '.join(sorted(bars_by_symbol))}. R is broker money over money at risk.",
              f"Regimes by first fill: F1 deploy {args.f1_from} UTC, SL60 deploy {args.sl60_from} UTC (both inclusive).", ""]
    report = build_wr1_report(trades, unjoined, broker_plans, Path(args.repo), header, f1_from=f1_from, sl60_from=sl60_from, as_of=min(end, dt.datetime.now(UTC).timestamp()),
                              redis_text=Path(args.redis_metrics).read_text(encoding="utf-8"))
  else:
    header = ["# FXR1: where the Auto Algo strategies lose", "", window_text + f"Bars for: {', '.join(sorted(bars_by_symbol))}. R is broker money over money at risk.", ""]
    report = build_report(trades, unjoined, broker_plans, Path(args.repo), header)
  write_out(Path(args.out), "report.md", report)
  print(report)


if __name__ == "__main__":
  main()
