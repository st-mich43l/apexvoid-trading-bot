"""RC-1 replay: the Algo Bot's real planner on real production XAU opportunities, baseline (``entry_risk.mode: off``) against RC-1 (``enforce``).

Offline and read-only: it reads five exported files and writes a report. It never touches Postgres, Redis or a broker.

Inputs (``--data``), exported from production with read-only sessions (see docs/strategies/rc1-risk-capped-entry.md for the exact commands):

  opps_full.jsonl   one line per XAU opportunity: {"id","state","terminal_at","envelope": <creation_envelope>}
  bars_M15.jsonl    one Redis ``bars:XAU:M15`` member per line ({"t","o","h","l","c","v"}, BID); bars_M5.jsonl likewise (optional)
  snaps.jsonl       auto_trade_plan_snapshots rows (plan_id, opportunity_id, admitted_at, final_stop_pips, entry, ...)
  results.jsonl     auto_trade_results rows (trade_stream = 'algo_auto' only)

Method (no look-ahead): for every opportunity the real adapter (``go_opportunity_policy.build_strategy_match``) builds the StrategyMatch from the creation
envelope, then at each bar close from the opportunity's creation to its expiry (or invalidation) the REAL ``build_trade_plan_from_strategy_match`` is asked for a
plan with the quote of that close (bid = the bar's close, ask = bid + 3 pips, the executable side by direction). The first accepted plan is the admitted plan; a
rejection moves on to the next close. Both modes run the same code on the same inputs, the only difference is the switch ``entry_risk.mode``.

The admitted plan is then simulated forward on the bars (``xau_review_replay.simulate_ladder``, the forward model of the X0 review): legs fill when the bid/ask
touches them, a bar that touches stop and target is a stop, TP1..TP4 at 1R..4R of the plan's own first-leg risk close 40/20/20/20, the stop moves to L1 +/- 6 ticks
at TP1, 24 h horizon. Results are in R of the plan's OWN volume-weighted planned risk, which is the money unit: XAU sizing uses the equity table, so every plan risks
the same share of equity whatever its stop (a narrower stop gets more volume).

What it does not replay (and the report says so): the arbitration, the same-direction / currency exposure gates, the candle-confirmation wait and the owner's
admission rules. "Admitted" therefore means "the planner would have produced a plan", an upper bound on what the whole pipeline would have executed.

  python scripts/rc1_replay.py --data DIR --out DIR [--bars M15|M5] [--limit N] [--since TS] [--workers N]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from collections import Counter, defaultdict
from decimal import Decimal
import multiprocessing

os.environ.setdefault("APEXVOID_CONFIG_FILE", os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"))
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PIP = 0.1
SPREAD = 0.3  # 3 pips, the replay's default (xau_review_replay.DEFAULT_SPREAD_PIPS)
BAR_SECONDS = {"M5": 300, "M15": 900}
BARS = None  # per-process, set by init()
CFG = None


def load_bars(path: str, tf: str):
  from scripts.xau_review_replay import make_bars

  rows = []
  with open(path) as handle:
    for line in handle:
      line = line.strip()
      if line:
        d = json.loads(line)
        rows.append((int(d["t"]), d["o"], d["h"], d["l"], d["c"]))
  return make_bars(tf, f"redis:{tf}", rows)


def init(data_dir: str, tf: str):
  global BARS, CFG
  from app.autotrade import trade_plan_builder  # noqa: F401  (imported first: execution_policy imported alone trips an import cycle)
  from app.autotrade.execution_policy import _instrument_context
  from app.core.config import runtime_config

  BARS = load_bars(os.path.join(data_dir, f"bars_{tf}.jsonl"), tf)
  CFG = _instrument_context("XAU", runtime_config)


class _Mode:
  """Switch ``entry_risk.mode`` for one planner call by replacing the settings reader both planner modules import."""

  def __init__(self, mode: str):
    self.mode = mode

  def __enter__(self):
    from app.autotrade import execution_policy, risk_capped_entry as rc, trade_plan_builder

    self.mods = (execution_policy, trade_plan_builder)
    self.saved = [m.entry_risk_settings for m in self.mods]
    original = rc.entry_risk_settings
    mode = self.mode

    def reader(cfg):
      settings = original(cfg)
      return settings if mode == "enforce" else rc.EntryRiskSettings(
        mode="off", refinement_enabled=settings.refinement_enabled, maximum_stop_pips=settings.maximum_stop_pips,
        minimum_entry_zone_width_pips=settings.minimum_entry_zone_width_pips, enforce_before_submission=settings.enforce_before_submission,
      )

    for m in self.mods:
      m.entry_risk_settings = reader
    return self

  def __exit__(self, *exc):
    for m, saved in zip(self.mods, self.saved):
      m.entry_risk_settings = saved


def legs_of(plan):
  entry = plan.entry
  if entry.legs:
    return [(float(leg.price), float(leg.volume_ratio), leg.order_type) for leg in entry.legs]
  return [(float(entry.order_price), 1.0, "limit")]


def run_mode(match, mode: str, opp_id: str, times: list[int], bars):
  """First accepted plan (or the rejection history) for one mode."""
  from app.autotrade import trade_plan_builder as builder
  from app.autotrade.risk_capped_entry import RISK_REJECTION_CODES  # noqa: F401

  buy = match.direction == "BUY"
  reasons: Counter = Counter()
  first_reason = None
  with _Mode(mode):
    for t in times:
      i = bars.first_at_or_after(t - BAR_SECONDS[bars.tf])
      if i >= len(bars.t) or bars.t[i] != t - BAR_SECONDS[bars.tf]:
        continue
      bid = bars.c[i]
      quote = round(bid + (SPREAD if buy else 0.0), 2)
      try:
        plan = builder.build_trade_plan_from_strategy_match(
          match, plan_id=f"replay:{mode}:{opp_id}", setup_id="setup", thesis_id="thesis", pip_size=Decimal("0.1"), spot_price=bid, regime="trend",
          executable_quote=quote, cfg=CFG, max_volume=100_000_000, now_ts=t,
        )
      except builder.TradePlanBuildRejected as exc:
        reasons[exc.reason_code] += 1
        first_reason = first_reason or exc.reason_code
        continue
      except Exception as exc:  # noqa: BLE001 - a planner error is evidence, never swallowed silently
        reasons[f"error:{type(exc).__name__}"] += 1
        first_reason = first_reason or f"error:{type(exc).__name__}"
        continue
      return {"plan": plan, "at": t, "quote": quote, "reasons": dict(reasons), "first_reason": first_reason}
  return {"plan": None, "at": None, "reasons": dict(reasons), "first_reason": first_reason}


def simulate(plan, at: int, bars):
  from scripts.xau_review_replay import simulate_ladder

  buy = plan.analysis.direction == "BUY"
  legs = legs_of(plan)
  stop = float(plan.stop.price)
  risk_unit = sum(ratio * abs(price - stop) for price, ratio, _ in legs) / PIP / sum(ratio for _, ratio, _ in legs)
  fill_end = int(plan.entry.expires_at)
  result = simulate_ladder(
    bars, buy=buy, legs=[(p, r) for p, r, _ in legs], stop=stop, start_ts=at, fill_end_ts=fill_end, risk_unit_pips=risk_unit,
  )
  return result, risk_unit


def evaluate(args):
  from app.analysis_client.models import parse_analysis_event
  from app.autotrade import go_opportunity_policy as go
  from app.autotrade import risk_capped_entry as rc

  row, tf = args
  env = row["envelope"]
  payload = env["payload"]
  out = {"id": row["id"], "strategy": payload["strategy"], "direction": payload["direction"], "created_at": payload["created_at"], "state": row["state"]}
  try:
    event = parse_analysis_event("analysis.opportunity.v1", json.dumps(env))
    match = go.build_strategy_match(event, profile=go.REVIEWED_SCOPES[payload["strategy"]], now=payload["created_at"] + 30)
  except Exception as exc:  # noqa: BLE001
    out["adapter"] = f"error:{type(exc).__name__}"
    return out
  if match is None:
    out["adapter"] = "not_adapted"
    return out
  out["adapter"] = "ok"
  from app.autotrade.strategy_taxonomy import is_m1_scalp_strategy, is_scalp_strategy
  out["scalp_lane"] = bool(is_m1_scalp_strategy(str(match.strategy)) or is_scalp_strategy(str(match.strategy), strategy_mode=str(match.strategy_mode or "")))
  step = BAR_SECONDS[tf]
  start = payload["created_at"]
  end = payload["expires_at"]
  if row["state"] == "invalidated" and row.get("terminal_at"):
    end = min(end, int(row["terminal_at"]))
  first = start + (-start) % step
  times = list(range(first, end, step))
  out["evaluations"] = len(times)
  low, high, stop = float(match.entry_low), float(match.entry_high), float(match.go_invalidation_price or 0.0)
  buy = match.direction == "BUY"
  out["ae_zone"] = [low, high]
  out["ae_invalidation"] = stop
  out["ae_width_pips"] = round((high - low) / PIP, 1)
  out["ae_max_risk_pips"] = round(((high - stop) if buy else (stop - low)) / PIP, 1)
  refined = rc.refine_entry_zone(
    direction=match.direction, low=low, high=high, invalidation=stop, pip_size="0.1", digits=2, settings=rc.EntryRiskSettings(mode="enforce"),
  )
  out["geometry"] = refined.reason
  out["sensitivity"] = {}
  for width in (30, 25, 20, 15, 10):
    alt = rc.refine_entry_zone(
      direction=match.direction, low=low, high=high, invalidation=stop, pip_size="0.1", digits=2,
      settings=rc.EntryRiskSettings(mode="enforce", minimum_entry_zone_width_pips=Decimal(width)),
    )
    out["sensitivity"][str(width)] = alt.reason
  out["geometry_width_pips"] = float(refined.width_pips) if refined.width_pips is not None else None
  for mode in ("off", "enforce"):
    res = run_mode(match, mode, row["id"], times, BARS)
    plan = res["plan"]
    entry = {"reasons": res["reasons"], "first_reason": res["first_reason"], "admitted": plan is not None}
    if plan is not None:
      legs = legs_of(plan)
      sim, risk_unit = simulate(plan, res["at"], BARS)
      sign = 1 if buy else -1
      worst = max((price - float(plan.stop.price)) * sign / PIP for price, _, _ in legs)
      entry.update({
        "at": res["at"], "route": plan.entry.type, "stop": float(plan.stop.price), "stop_pips": round(worst, 2), "risk_unit_pips": round(risk_unit, 2),
        "legs": [[p, r, o] for p, r, o in legs], "widened": abs(float(plan.stop.price) - stop) > 1e-9 and ((float(plan.stop.price) < stop) if buy else (float(plan.stop.price) > stop)),
        "max_stop_distance": str(getattr(plan.entry, "max_stop_distance", None)),
        "risk_leg_pips": None if plan.entry.risk_leg is None else round((float(plan.entry.risk_leg.price) - float(plan.stop.price)) * sign / PIP, 2),
        "r": sim["r"], "outcome": sim["outcome"], "fills": sim["fills"], "missed": sim["missed"], "flags": sim["flags"],
      })
    out[mode] = entry
  return out


# ----------------------------------------------------------------------------------------------------------------------------------------------------------------
# Reporting


def pct(a, b):
  return f"{100.0 * a / b:.1f}%" if b else "n/a"


def quantiles(values):
  values = sorted(values)
  if not values:
    return "n/a"
  q = lambda p: values[min(len(values) - 1, int(p * (len(values) - 1) + 0.5))]  # noqa: E731
  return f"min {values[0]:.1f} / p25 {q(0.25):.1f} / median {q(0.5):.1f} / p75 {q(0.75):.1f} / p90 {q(0.9):.1f} / max {values[-1]:.1f}"


def stats(rows):
  """Trade statistics over simulated, filled plans (each row has ``r``)."""
  rs = [r["r"] for r in rows if r.get("r") is not None and not r.get("missed")]
  if not rs:
    return {"n": 0}
  wins = [x for x in rs if x > 0]
  losses = [x for x in rs if x < 0]
  ordered = sorted(rows, key=lambda r: r["at"])
  equity = peak = drawdown = 0.0
  for r in ordered:
    if r.get("r") is None or r.get("missed"):
      continue
    equity += r["r"]
    peak = max(peak, equity)
    drawdown = max(drawdown, peak - equity)
  gross_loss = -sum(losses)
  return {
    "n": len(rs), "win_rate": len(wins) / len(rs), "net_r": sum(rs), "expectancy": sum(rs) / len(rs), "profit_factor": (sum(wins) / gross_loss) if gross_loss else float("inf"),
    "max_drawdown_r": drawdown, "stdev_r": statistics.pstdev(rs) if len(rs) > 1 else 0.0,
  }


def fmt_stats(s):
  if not s.get("n"):
    return "n=0"
  pf = "inf" if math.isinf(s["profit_factor"]) else f"{s['profit_factor']:.2f}"
  return f"n={s['n']}, win rate {100 * s['win_rate']:.1f}%, net {s['net_r']:+.2f}R, expectancy {s['expectancy']:+.3f}R, profit factor {pf}, max drawdown {s['max_drawdown_r']:.2f}R"


def bootstrap_diff(pairs, n=4000, seed=7):
  """95% bootstrap interval of the mean paired difference (RC-1 minus baseline) over opportunities admitted by both."""
  import random

  rng = random.Random(seed)
  if len(pairs) < 5:
    return None
  diffs = [b - a for a, b in pairs]
  means = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(n))
  return sum(diffs) / len(diffs), means[int(0.025 * n)], means[int(0.975 * n)]


def report(rows, snaps, results, window, tf, out_path):
  lines = []
  w = lines.append
  adapted = [r for r in rows if r.get("adapter") == "ok"]
  w("# RC-1 replay: baseline (entry_risk off) vs RC-1 (enforce), standard XAU")
  w("")
  w(f"Window: {window}. Bars: {tf} bid, quote = bar close, ask = bid + 3 pips. {len(rows)} XAU opportunities in the window, {len(adapted)} adapted by the real Go adapter "
    f"({Counter(r.get('adapter') for r in rows if r.get('adapter') != 'ok') or 'none refused'}).")
  w("")
  # geometry
  w("## 1. Geometry of the opportunities AE published (no quote, no bars)")
  w("")
  std = [r for r in adapted if not r["scalp_lane"]]
  scalp_rows = [r for r in adapted if r["scalp_lane"]]
  w(f"Standard XAU (non-scalp lane) opportunities: {len(std)}. Widest-leg risk at AE's zone (proximal edge to invalidation): {quantiles([r['ae_max_risk_pips'] for r in std])} pips.")
  over = [r for r in std if r["ae_max_risk_pips"] > 50.0]
  w(f"Above the 50-pip ceiling at the proximal edge: {len(over)} of {len(std)} ({pct(len(over), len(std))}). Zone width: {quantiles([r['ae_width_pips'] for r in std])} pips.")
  w("")
  w("| RC-1 verdict on the zone | opportunities | share |")
  w("|---|---|---|")
  geo = Counter(r["geometry"] for r in std)
  for key, count in sorted(geo.items(), key=lambda kv: -kv[1]):
    w(f"| {key} | {count} | {pct(count, len(std))} |")
  refined_w = [r["geometry_width_pips"] for r in std if r["geometry"] == "risk_capped_entry_refined" and r["geometry_width_pips"] is not None]
  if refined_w:
    w("")
    w(f"Refined zone width (where refined): {quantiles(refined_w)} pips.")
  w("")
  w("")
  w("Sensitivity of the geometry to the minimum refined-zone width (a config value, `entry_risk.minimum_entry_zone_width_pips`; ships at 0 = off; 30 was the first RC-1 default):")
  w("")
  w("| minimum width | zone usable (refined or unchanged) | share of standard opportunities |")
  w("|---|---|---|")
  for width in ("30", "25", "20", "15", "10"):
    usable = sum(1 for r in std if r["sensitivity"][width] in ("risk_capped_entry_refined", "risk_capped_entry_unchanged"))
    w(f"| {width} pips | {usable} | {pct(usable, len(std))} |")
  w("")
  # admission
  w("## 2. What the real planner admits, by strategy (quote-aware, first accepted plan per opportunity)")
  w("")
  w("| strategy | opps | baseline admitted | RC-1 admitted | both | recovered (RC-1 only) | lost (baseline only) |")
  w("|---|---|---|---|---|---|---|")
  by_strategy = defaultdict(list)
  for r in std:
    by_strategy[r["strategy"]].append(r)
  tot = Counter()
  for name, group in sorted(by_strategy.items(), key=lambda kv: -len(kv[1])):
    a = sum(1 for r in group if r["off"]["admitted"])
    b = sum(1 for r in group if r["enforce"]["admitted"])
    both = sum(1 for r in group if r["off"]["admitted"] and r["enforce"]["admitted"])
    rec = sum(1 for r in group if r["enforce"]["admitted"] and not r["off"]["admitted"])
    lost = sum(1 for r in group if r["off"]["admitted"] and not r["enforce"]["admitted"])
    w(f"| {name} | {len(group)} | {a} | {b} | {both} | {rec} | {lost} |")
    tot.update({"n": len(group), "a": a, "b": b, "both": both, "rec": rec, "lost": lost})
  w(f"| **all** | {tot['n']} | {tot['a']} | {tot['b']} | {tot['both']} | {tot['rec']} | {tot['lost']} |")
  w("")
  w("Why RC-1 did not admit what the baseline did (the opportunity's most frequent planner rejection under RC-1, or the first one if it was never admitted):")
  w("")
  lost_reasons = Counter()
  for r in std:
    if r["off"]["admitted"] and not r["enforce"]["admitted"]:
      reasons = r["enforce"]["reasons"]
      lost_reasons[max(reasons, key=reasons.get) if reasons else "none"] += 1
  for key, count in lost_reasons.most_common():
    w(f"- {key}: {count}")
  w("")
  w("Why the baseline did not admit what RC-1 did:")
  w("")
  rec_reasons = Counter()
  for r in std:
    if r["enforce"]["admitted"] and not r["off"]["admitted"]:
      reasons = r["off"]["reasons"]
      rec_reasons[max(reasons, key=reasons.get) if reasons else "none"] += 1
  for key, count in rec_reasons.most_common() or [("none", 0)]:
    w(f"- {key}: {count}")
  w("")
  w("All planner refusals under RC-1 across every evaluation (a refusal moves to the next bar close, so one opportunity counts many times):")
  w("")
  allr = Counter()
  for r in std:
    allr.update(r["enforce"]["reasons"])
  for key, count in allr.most_common(14):
    w(f"- {key}: {count}")
  w("")
  # stops
  both_rows = [r for r in std if r["off"]["admitted"] and r["enforce"]["admitted"]]
  off_rows = [r["off"] for r in std if r["off"]["admitted"]]
  rc_rows = [r["enforce"] for r in std if r["enforce"]["admitted"]]
  w("## 3. Stops and legs")
  w("")
  w(f"Baseline widest-leg stop (pips): {quantiles([x['stop_pips'] for x in off_rows])}")
  w(f"RC-1 widest-leg stop (pips): {quantiles([x['stop_pips'] for x in rc_rows])}")
  w(f"Baseline plans above 50 pips: {sum(1 for x in off_rows if x['stop_pips'] > 50.0001)} of {len(off_rows)}. RC-1 plans above 50 pips: {sum(1 for x in rc_rows if x['stop_pips'] > 50.0001)} of {len(rc_rows)}.")
  w(f"Baseline stop moved outward from AE's invalidation (old floor widening): {sum(1 for x in off_rows if x['widened'])} of {len(off_rows)}. RC-1: {sum(1 for x in rc_rows if x['widened'])} of {len(rc_rows)}.")
  w(f"Baseline legs per plan: {Counter(len(x['legs']) for x in off_rows)}. RC-1: {Counter(len(x['legs']) for x in rc_rows)}.")
  three = [x for x in rc_rows if len(x["legs"]) == 3]
  w(
    f"RC-1 three-leg plans: {len(three)} of {len(rc_rows)}; with the risk leg exactly 15 pips from the stop: {sum(1 for x in three if x.get('risk_leg_pips') == 15.0)}; "
    f"stop exactly 50 pips from the shallow leg: {sum(1 for x in three if x['stop_pips'] == 50.0)}; every leg 50/40/30: "
    f"{sum(1 for x in three if [round((x['legs'][i][0] - x['stop']) * (1 if x['legs'][0][0] > x['stop'] else -1) / PIP, 1) for i in range(3)] == [50.0, 40.0, 30.0])}. "
    f"Single-leg plans (one price, not a ladder): {dict(Counter(r['strategy'] for r in std if r['enforce']['admitted'] and len(r['enforce']['legs']) == 1))}."
  )
  w("")
  # performance
  w("## 4. Simulated outcomes (forward model, R of each plan's own weighted planned risk)")
  w("")
  w(f"- Baseline, every plan it admitted: {fmt_stats(stats(off_rows))}")
  w(f"- RC-1, every plan it admitted: {fmt_stats(stats(rc_rows))}")
  w(f"- Baseline on the {len(both_rows)} opportunities both modes admitted: {fmt_stats(stats([r['off'] for r in both_rows]))}")
  w(f"- RC-1 on the same {len(both_rows)}: {fmt_stats(stats([r['enforce'] for r in both_rows]))}")
  rec_rows = [r["enforce"] for r in std if r["enforce"]["admitted"] and not r["off"]["admitted"]]
  lost_rows = [r["off"] for r in std if r["off"]["admitted"] and not r["enforce"]["admitted"]]
  w(f"- Recovered by RC-1 only: {fmt_stats(stats(rec_rows))}")
  w(f"- Lost by RC-1 (baseline only): {fmt_stats(stats(lost_rows))}")
  for label, group in (("Baseline", off_rows), ("RC-1", rc_rows)):
    filled = [x for x in group if not x["missed"] and x.get("r") is not None]
    missed = sum(1 for x in group if x["missed"])
    all3 = sum(1 for x in filled if all(x["fills"]))
    mean_legs = statistics.mean(sum(1 for f in x["fills"] if f) / max(len(x["fills"]), 1) for x in filled) if filled else 0.0
    w(f"- {label}: missed (never filled) {missed} of {len(group)}; plans with every leg filled {all3} of {len(filled)}; mean share of legs filled {100 * mean_legs:.1f}%; "
      f"outcomes {dict(Counter(x['outcome'] for x in group))}")
  pairs = [(r["off"]["r"], r["enforce"]["r"]) for r in both_rows if r["off"].get("r") is not None and r["enforce"].get("r") is not None]
  boot = bootstrap_diff(pairs)
  if boot:
    w(f"- Paired difference on the {len(pairs)} common opportunities (RC-1 minus baseline, R per opportunity): mean {boot[0]:+.3f}R, 95% bootstrap interval [{boot[1]:+.3f}, {boot[2]:+.3f}].")
  w("")
  w(f"Control, scalp lane ({len(scalp_rows)} opportunities, outside RC-1 by design): baseline admitted {sum(1 for r in scalp_rows if r['off']['admitted'])}, RC-1 admitted "
    f"{sum(1 for r in scalp_rows if r['enforce']['admitted'])}, plans with a different stop price or legs between the modes: "
    f"{sum(1 for r in scalp_rows if r['off']['admitted'] and r['enforce']['admitted'] and (r['off']['stop'] != r['enforce']['stop'] or r['off']['legs'] != r['enforce']['legs']))}.")
  w("")
  # fidelity
  w("## 5. Fidelity of the baseline replay against production")
  w("")
  snap_by_opp = {s["opportunity_id"]: s for s in snaps}
  match_rows = [(r, snap_by_opp[r["id"]]) for r in adapted if r["id"] in snap_by_opp]
  w(f"Opportunities in the window that production actually admitted (a plan snapshot exists): {len(match_rows)}.")
  agree = [(r, s) for r, s in match_rows if r["off"]["admitted"]]
  w(f"The baseline replay also admits: {len(agree)} of {len(match_rows)} ({pct(len(agree), len(match_rows))}).")
  if agree:
    same_stop = sum(1 for r, s in agree if abs(r["off"]["stop_pips"] - float(s["final_stop_pips"] or 0)) <= 2.0)
    w(f"Of those, the replayed widest-leg stop is within 2 pips of production's final_stop_pips: {same_stop} of {len(agree)} ({pct(same_stop, len(agree))}).")
    same_price = sum(1 for r, s in agree if s.get("final_stop_price") is not None and abs(r["off"]["stop"] - float(s["final_stop_price"])) <= 0.05)
    w(f"The replayed stop PRICE equals production's final_stop_price (within 0.05): {same_price} of {len(agree)} ({pct(same_price, len(agree))}). "
      "A stop price differs when the leg ladder differs (the replay admits on a bar close, production on its own tick), because the envelope minimum is measured from the widest leg.")
    same_zone_stop = sum(1 for r, s in agree if s.get("technical_invalidation") is not None and abs(r["ae_invalidation"] - float(s["technical_invalidation"])) <= 0.005)
    w(f"The adapter's invalidation equals the snapshot's technical_invalidation: {same_zone_stop} of {len(agree)} ({pct(same_zone_stop, len(agree))}).")
    w(f"Admission time, replay minus production (minutes): {quantiles([(r['off']['at'] - s['admitted_at']) / 60.0 for r, s in agree])}")
  w("")
  prod = [s for s in snaps if s.get("final_stop_pips") is not None]
  w("### What production actually traded (algo_auto plan snapshots, the whole export window)")
  w("")
  w(f"Plans: {len(prod)}. Final stop pips: {quantiles([float(s['final_stop_pips']) for s in prod])}. Above 50 pips: {sum(1 for s in prod if float(s['final_stop_pips']) > 50.0001)} ({pct(sum(1 for s in prod if float(s['final_stop_pips']) > 50.0001), len(prod))}).")
  adj = Counter(s.get("stop_adjustment") for s in prod)
  w(f"Stop adjustment recorded: {dict(adj)}.")
  prod_widened = sum(1 for s in prod if s.get("final_stop_price") is not None and s.get("technical_invalidation") is not None
                     and abs(float(s["final_stop_price"]) - float(s["technical_invalidation"])) > 0.005)
  w(f"Production stop beyond AE's technical invalidation (any widening): {prod_widened} of {len(prod)} ({pct(prod_widened, len(prod))}); the replayed baseline widened "
    f"{sum(1 for x in off_rows if x['widened'])} of {len(off_rows)} ({pct(sum(1 for x in off_rows if x['widened']), len(off_rows))}).")
  res_by_plan = {x["group_id"]: x for x in results}
  joined = [(s, res_by_plan[s["plan_id"]]) for s in prod if s["plan_id"] in res_by_plan and res_by_plan[s["plan_id"]].get("net_r") is not None]
  w("")
  w(f"Closed algo_auto results joined to those plans: {len(joined)}.")
  for label, pred in (("stop <= 50 pips", lambda s: float(s["final_stop_pips"]) <= 50.0001), ("stop > 50 pips", lambda s: float(s["final_stop_pips"]) > 50.0001)):
    group = [x for s, x in joined if pred(s)]
    rs = [x["net_r"] for x in group]
    if rs:
      wins = [v for v in rs if v > 0]
      gl = -sum(v for v in rs if v < 0)
      w(f"- {label}: n={len(rs)}, win rate {100 * len(wins) / len(rs):.1f}%, net {sum(rs):+.2f}R, expectancy {sum(rs) / len(rs):+.3f}R, profit factor {(sum(wins) / gl) if gl else float('inf'):.2f}")
    else:
      w(f"- {label}: n=0")
  w("")
  with open(out_path, "w") as handle:
    handle.write("\n".join(lines) + "\n")
  return "\n".join(lines)


def main():
  parser = argparse.ArgumentParser()
  parser.add_argument("--data", required=True)
  parser.add_argument("--out", required=True)
  parser.add_argument("--bars", default="M15", choices=("M15", "M5"))
  parser.add_argument("--limit", type=int, default=0)
  parser.add_argument("--since", type=int, default=0)
  parser.add_argument("--workers", type=int, default=12)
  args = parser.parse_args()
  os.makedirs(args.out, exist_ok=True)
  with open(os.path.join(args.data, "opps_full.jsonl")) as handle:
    opps = [json.loads(line) for line in handle if line.strip()]
  bars = load_bars(os.path.join(args.data, f"bars_{args.bars}.jsonl"), args.bars)
  lo, hi = bars.t[0], bars.t[-1]
  # Only opportunities whose whole evaluation window the bars cover: starting after the first bar and created at least 5 bars before the last one.
  opps = [o for o in opps if o["envelope"]["payload"]["created_at"] >= max(lo + 3600, args.since)]
  opps = [o for o in opps if o["envelope"]["payload"]["created_at"] <= hi - 5 * BAR_SECONDS[args.bars]]
  if args.limit:
    opps = opps[: args.limit]
  window = f"{opps[0]['envelope']['payload']['created_at']} to {opps[-1]['envelope']['payload']['created_at']} (unix), bars {args.bars} {lo} to {hi}"
  init(args.data, args.bars)  # in the parent: an import or config error fails here, and the forked workers inherit the loaded planner and bars
  with multiprocessing.get_context("fork").Pool(args.workers) as pool:
    rows = pool.map(evaluate, [(o, args.bars) for o in opps], chunksize=4)
  with open(os.path.join(args.out, f"rc1_replay_rows_{args.bars}.json"), "w") as handle:
    json.dump(rows, handle)

  def load(name):
    path = os.path.join(args.data, name)
    if not os.path.exists(path):
      return []
    with open(path) as h:
      return [json.loads(line) for line in h if line.strip()]

  snaps, results = load("snaps.jsonl"), load("results.jsonl")
  text = report(rows, snaps, results, window, args.bars, os.path.join(args.out, f"rc1_replay_{args.bars}.md"))
  print(text)


if __name__ == "__main__":
  main()
