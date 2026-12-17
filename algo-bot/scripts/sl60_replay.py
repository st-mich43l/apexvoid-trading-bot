#!/usr/bin/env python3
"""PR-SL60 replay: the Algo Bot's real planner on the opportunities the Analysis Engine publishes, master against this branch, on the capture's own M5 bars.

Read-only research tooling. It changes no strategy and no configuration, and touches no Postgres, Redis or broker.

Inputs: a capture (``SYMBOL.json``, broker trendbars exported for PAR1) and the envelopes ``cmd/replay`` wrote over it, once with the Analysis Engine of master and once
with the branch:

    replay -capture XAU.json -config config/apexvoid.yml -symbol XAU -envelopes-out DIR/XAU.jsonl

Each tree plans its OWN envelopes (the branch publishes the wide structures master refused). ``plan`` is run once per tree, from that tree's checkout (``--tree``), because the
planner under test is the tree's own code and configuration:

    python algo-bot/scripts/sl60_replay.py plan --tree TREE --capture XAU.json --envelopes DIR/XAU.jsonl --out rows_TREE.jsonl [--workers N]
    python algo-bot/scripts/sl60_replay.py report --base rows_base.jsonl --branch rows_sl60.jsonl --out report.md
    python algo-bot/scripts/sl60_replay.py --selftest

Method (no look-ahead). For every standard-lane XAU opportunity the real adapter builds the StrategyMatch from the creation envelope. At each M5 close from the creation to
the end of the F1 entry window (the confirmation bar's close + 60 minutes, or the opportunity's own expiry) at which the executable quote (BUY: bid + 3 pips, SELL: bid) is
INSIDE Go's entry zone, the real ``build_trade_plan_from_strategy_match`` is asked for a plan with that publication time; a refusal moves on to the next close. The first
accepted plan is the published plan. It is then simulated forward on the bars (``xau_review_replay.simulate_ladder``: a leg fills when the bid/ask touches it, a bar that touches
the stop and a target is a stop, TP1..TP4 at 1R..4R of the plan's own first-leg risk close 40/20/20/20, break-even after TP1, every unfilled leg cancelled at
``entry.expires_at``, 24 h horizon). R is the plan's own volume-weighted planned risk, the same unit RC-1 used, so a 50-pip plan and a 60-pip plan are comparable in money.

What it does not replay (the report says so): the arbitration, the same-direction and currency exposure gates, the candle-confirmation wait, the Analysis Engine's later
invalidation of an opportunity (an invalidated opportunity would have cancelled its unfilled legs), the dynamic two-target rule (every plan is simulated with the four-level
ladder) and the account's volume floor (no equity, so every plan keeps three legs). "Published" therefore means "the planner would have produced a plan".
"""
from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import strategy_math as sm  # noqa: E402

PIP = 0.1
SPREAD = 0.3  # 3 pips, xau_review_replay.DEFAULT_SPREAD_PIPS
BAR = 300
FRESH_MINUTES = 60
STATE: dict = {}


def thesis_key(payload: dict) -> str:
  return sm.thesis_of(payload)


def load_bars(capture_path: str):
  from scripts.xau_review_replay import make_bars

  data = json.load(open(capture_path, encoding="utf-8"))
  rows = [(int(t), o, h, l, c) for t, o, h, l, c, *_ in data["timeframes"]["M5"]]
  return make_bars("M5", capture_path, rows)


def first_fill_ts(bars, *, buy: bool, price: float, start_ts: int, end_ts: int) -> int | None:
  """Open time of the first bar from ``start_ts`` (before ``end_ts``) that touches the shallow leg: the moment the first fill of the ladder happens."""
  i = bars.first_at_or_after(start_ts)
  while i < len(bars.t) and bars.t[i] < end_ts:
    if (bars.l[i] + SPREAD <= price) if buy else (bars.h[i] >= price):
      return bars.t[i]
    i += 1
  return None


def init(tree: str, capture: str) -> None:
  root = Path(tree).resolve()
  os.environ["APEXVOID_CONFIG_FILE"] = str(root / "config" / "apexvoid.demo.yml")
  sys.path.insert(0, str(root / "algo-bot"))
  from app.autotrade import trade_plan_builder  # noqa: F401  (imported first: execution_policy imported alone trips an import cycle)
  from app.autotrade.execution_policy import _instrument_context
  from app.core.config import runtime_config

  STATE["cfg"] = _instrument_context("XAU", runtime_config)
  STATE["bars"] = load_bars(capture)


def evaluate(line: str) -> dict | None:
  from decimal import Decimal

  from app.analysis_client.models import parse_analysis_event
  from app.autotrade import go_opportunity_policy as go
  from app.autotrade import reaction_freshness
  from app.autotrade import trade_plan_builder as builder
  from app.autotrade.execution_policy import evaluate_execution_policy
  from app.autotrade.strategy_taxonomy import is_m1_scalp_strategy, is_scalp_strategy

  env = json.loads(line)
  payload = env["payload"]
  out = {"strategy": payload["strategy"], "direction": payload["direction"], "created_at": int(payload["created_at"]), "thesis": thesis_key(payload), "published": False}
  try:
    event = parse_analysis_event("analysis.opportunity.v1", json.dumps(env))
    match = go.build_strategy_match(event, profile=go.REVIEWED_SCOPES[payload["strategy"]], now=int(payload["created_at"]) + 30)
  except Exception as exc:  # noqa: BLE001
    out["adapter"] = f"error:{type(exc).__name__}"
    return out
  if match is None:
    out["adapter"] = "not_adapted"
    return out
  if is_m1_scalp_strategy(str(match.strategy)) or is_scalp_strategy(str(match.strategy), strategy_mode=str(match.strategy_mode or "")):
    return None  # the scalp lane is not SL60's
  out["adapter"] = "ok"
  bars, cfg = STATE["bars"], STATE["cfg"]
  buy = match.direction == "BUY"
  low, high = float(match.entry_low), float(match.entry_high)
  stop_go = float(match.go_invalidation_price or 0.0)
  out["go_stop_pips"] = round(((high - stop_go) if buy else (stop_go - low)) / PIP, 1) if stop_go else None
  confirm_close = int(reaction_freshness.confirmation_close_ts(match))
  window_end = min(int(payload["expires_at"]), confirm_close + FRESH_MINUTES * 60)
  out["confirm_close"] = confirm_close
  start = int(payload["created_at"])
  first = start + (-start) % BAR
  reasons: Counter = Counter()
  for t in range(first, window_end + 1, BAR):
    i = bars.first_at_or_after(t - BAR)
    if i >= len(bars.t) or bars.t[i] != t - BAR:
      continue
    bid = bars.c[i]
    quote = round(bid + (SPREAD if buy else 0.0), 2)
    if not (low <= quote <= high):
      reasons["quote_outside_zone"] += 1
      continue
    try:
      plan = builder.build_trade_plan_from_strategy_match(
        match, plan_id=f"replay:{payload['strategy']}:{start}", setup_id="setup", thesis_id="thesis", pip_size=Decimal("0.1"), spot_price=bid, regime="trend",
        executable_quote=quote, cfg=cfg, max_volume=100_000_000, publication_ts=t,
      )
    except builder.TradePlanBuildRejected as exc:
      reasons[exc.reason_code] += 1
      out["case"] = (exc.measured or {}).get("sl60_case") or out.get("case")
      continue
    except Exception as exc:  # noqa: BLE001 - a planner error is evidence, never swallowed silently
      reasons[f"error:{type(exc).__name__}"] += 1
      continue
    case = None
    try:
      case = evaluate_execution_policy(match, spot_price=bid, regime="trend", pip_size=0.1, cfg=cfg, executable_quote=quote).measured.get("sl60_case")
    except Exception:  # noqa: BLE001
      pass
    sign = 1 if buy else -1
    legs = [(float(leg.price), float(leg.volume_ratio)) for leg in plan.entry.legs] or [(float(plan.entry.order_price), 1.0)]
    stop = float(plan.stop.price)
    risk_unit = sum(ratio * abs(price - stop) for price, ratio in legs) / PIP / sum(ratio for _, ratio in legs)
    from scripts.xau_review_replay import simulate_ladder

    entry_expires = int(plan.entry.expires_at)
    sim = simulate_ladder(bars, buy=buy, legs=legs, stop=stop, start_ts=t, fill_end_ts=entry_expires, risk_unit_pips=risk_unit)
    filled = not sim["missed"] and sim["r"] is not None
    fill_ts = first_fill_ts(bars, buy=buy, price=legs[0][0], start_ts=t, end_ts=entry_expires) if filled else None
    out.update({
      "published": True, "at": t, "case": case or out.get("case"), "route": plan.entry.type, "stop": stop, "stop_pips": round(max((p - stop) * sign for p, _ in legs) / PIP, 2),
      "risk_unit_pips": round(risk_unit, 2), "legs": legs, "entry_expires_at": entry_expires, "go_expires_at": int(plan.expires_at),
      "filled": filled, "first_fill_ts": fill_ts, "entry_wait": (fill_ts - t) if fill_ts else None, "r": sim["r"] if filled else None,
      "outcome": sim["outcome"], "flags": sim["flags"], "late_fill": bool(fill_ts and fill_ts > confirm_close + FRESH_MINUTES * 60),
    })
    break
  out["reasons"] = dict(reasons)
  if not out["published"]:
    out["first_reason"] = next((k for k in reasons if k != "quote_outside_zone"), "quote_outside_zone" if reasons else "no_window")
  return out


def run_plan(args) -> None:
  lines = [ln for ln in Path(args.envelopes).read_text(encoding="utf-8").splitlines() if ln.strip()]
  with multiprocessing.Pool(args.workers, initializer=init, initargs=(args.tree, args.capture)) as pool:
    rows = [r for r in pool.imap(evaluate, lines, chunksize=8) if r is not None]
  with open(args.out, "w", encoding="utf-8") as handle:
    for row in rows:
      handle.write(json.dumps(row) + "\n")
  print(f"{len(rows)} standard-lane opportunities from {len(lines)} envelopes -> {args.out}")


# -- report -------------------------------------------------------------------------------------------------------------------------------------------------------

def load_rows(path: str) -> list[dict]:
  return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


def pct(values: list[float], q: float) -> float | None:
  if not values:
    return None
  values = sorted(values)
  k = (len(values) - 1) * q
  lo, hi = math.floor(k), math.ceil(k)
  return values[lo] + (values[hi] - values[lo]) * (k - lo)


def per_thesis(rows: list[dict]) -> list[dict]:
  """The first published plan of every (strategy, thesis), in time order: the Algo Bot claims one trade per structural zone."""
  seen: set[tuple[str, str]] = set()
  out = []
  for row in sorted(rows, key=lambda r: r["created_at"]):
    if not row.get("published"):
      continue
    key = (row["strategy"], row["thesis"])
    if key in seen:
      continue
    seen.add(key)
    out.append(row)
  return out


def summarize(rows: list[dict]) -> dict[str, dict]:
  by: dict[str, list[dict]] = defaultdict(list)
  for row in rows:
    by[row["strategy"]].append(row)
  result: dict[str, dict] = {}
  for strategy, items in sorted(by.items()):
    plans = per_thesis(items)
    filled = [p for p in plans if p["filled"]]
    waits = [p["entry_wait"] for p in filled if p["entry_wait"] is not None]
    refused = Counter(r.get("first_reason") for r in items if not r["published"] and r.get("adapter") == "ok")
    result[strategy] = {
      "opportunities": len({r["thesis"] for r in items}), "published": len(plans), "cases": Counter(p.get("case") or "-" for p in plans),
      "filled": len(filled), "fill_rate": (len(filled) / len(plans)) if plans else None, "wait_median": pct(waits, 0.5), "wait_p90": pct(waits, 0.9),
      "stop_pips": sorted({p["stop_pips"] for p in plans}), "late": sum(1 for p in plans if p.get("late_fill")),
      "stats": sm.stats([p["r"] for p in filled]), "pips": [round(p["r"] * p["risk_unit_pips"], 1) for p in filled], "refused": refused,
      "case_c": sum(1 for r in items if not r["published"] and (r.get("case") == "c")),
    }
  return result


def fmt_minutes(seconds: float | None) -> str:
  return "-" if seconds is None else f"{seconds / 60:.0f} min"


def render(base: list[dict], branch: list[dict]) -> str:
  a, b = summarize(base), summarize(branch)
  lines = ["# SL60 replay: master against the branch, standard XAU, 1 Sep - 15 Dec 2026", ""]
  lines += [
    "One trade per thesis (the first published plan of a structural zone). R is each plan's own volume-weighted planned risk. Filled = a leg touched before `entry.expires_at`.", "",
    "| strategy | tree | theses | published | case a / b / c | filled | fill rate | wait median / p90 | stop pips (worst leg) |", "|---|---|---:|---:|---|---:|---:|---|---|",
  ]
  for strategy in sorted(set(a) | set(b)):
    for label, table in (("master", a), ("branch", b)):
      s = table.get(strategy)
      if s is None:
        continue
      c = s["cases"]
      lines.append(
        f"| {strategy} | {label} | {s['opportunities']} | {s['published']} | {c.get('a', 0)} / {c.get('b', 0)} / {s['case_c']} | {s['filled']} | "
        f"{'-' if s['fill_rate'] is None else format(s['fill_rate'], '.0%')} | {fmt_minutes(s['wait_median'])} / {fmt_minutes(s['wait_p90'])} | "
        f"{', '.join(str(x) for x in s['stop_pips'][:6]) or '-'}{' ...' if len(s['stop_pips']) > 6 else ''} |"
      )
  lines += ["", "## Filled plans: `strategy_math.stats`", "", "```"]
  for strategy in sorted(set(a) | set(b)):
    for label, table in (("master", a), ("branch", b)):
      s = table.get(strategy)
      if s is not None:
        lines.append(sm.fmt(f"{strategy[:14]} {label}", s["stats"]))
  lines.append("```")
  for label, rows in (("master", base), ("branch", branch)):
    plans = per_thesis(rows)
    filled = [p for p in plans if p["filled"]]
    lines += ["", f"### All standard XAU strategies, {label}", "", "```", sm.fmt(f"all {label}", sm.stats([p["r"] for p in filled])),
              f"published {len(plans)}, filled {len(filled)}, late fills {sum(1 for p in plans if p.get('late_fill'))}", "```"]
  lines += ["", "## Why theses were not published (branch / master, first refusal)", ""]
  for strategy in sorted(set(a) | set(b)):
    ra = (b.get(strategy) or {}).get("refused") or Counter()
    rb = (a.get(strategy) or {}).get("refused") or Counter()
    if ra or rb:
      lines.append(f"- {strategy}: branch {dict(ra.most_common(4))}; master {dict(rb.most_common(4))}")
  lines += [
    "", "## What this does not replay", "",
    "The arbitration, the same-direction and currency exposure gates, the candle-confirmation wait, the Analysis Engine's later invalidation of an opportunity (which would cancel its unfilled legs),",
    "the dynamic two-target rule (every plan is simulated with four targets), and the account's volume floor (no equity: every plan keeps three legs). The same simulator runs on both trees.",
  ]
  return "\n".join(lines) + "\n"


def selftest() -> None:
  rows = [
    {"strategy": "demand", "thesis": "t1", "created_at": 1, "published": True, "filled": True, "r": 1.0, "risk_unit_pips": 54, "entry_wait": 600, "stop_pips": 60.0, "case": "b", "adapter": "ok"},
    {"strategy": "demand", "thesis": "t1", "created_at": 2, "published": True, "filled": True, "r": -1.0, "risk_unit_pips": 54, "entry_wait": 300, "stop_pips": 60.0, "case": "b", "adapter": "ok"},
    {"strategy": "demand", "thesis": "t2", "created_at": 3, "published": False, "adapter": "ok", "first_reason": "noise_exceeds_fixed_stop", "case": "c"},
  ]
  s = summarize(rows)["demand"]
  assert (s["published"], s["filled"], s["case_c"]) == (1, 1, 1), s
  assert render(rows, rows).startswith("# SL60 replay")
  assert pct([1, 2, 3, 4], 0.5) == 2.5
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
  parser.add_argument("--selftest", action="store_true")
  sub = parser.add_subparsers(dest="command")
  plan = sub.add_parser("plan")
  plan.add_argument("--tree", required=True, help="a checkout of the repository: its algo-bot and config are the planner under test")
  plan.add_argument("--capture", required=True)
  plan.add_argument("--envelopes", required=True)
  plan.add_argument("--out", required=True)
  plan.add_argument("--workers", type=int, default=4)
  report = sub.add_parser("report")
  report.add_argument("--base", required=True)
  report.add_argument("--branch", required=True)
  report.add_argument("--out", required=True)
  args = parser.parse_args()
  if args.selftest:
    selftest()
  elif args.command == "plan":
    run_plan(args)
  elif args.command == "report":
    Path(args.out).write_text(render(load_rows(args.base), load_rows(args.branch)), encoding="utf-8")
    print(f"wrote {args.out}")
  else:
    parser.print_help()


if __name__ == "__main__":
  main()
