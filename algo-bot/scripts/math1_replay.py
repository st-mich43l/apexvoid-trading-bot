#!/usr/bin/env python3
"""PR-MATH1 before/after: what the measured thresholds do to every strategy on the same captures.

Read-only research tooling. It changes no strategy and no configuration. Inputs are two directories written by ``cmd/replay`` over the same captures, one with the
code and configuration of master (before) and one with this branch (after):

    replay -capture SYMBOL.json -config config/apexvoid.yml -symbol SYMBOL \
           -envelopes-out DIR/SYMBOL.jsonl -refusals-out DIR/SYMBOL.refusals.jsonl

For every (strategy, symbol) it reports the candidates (theses, one per structural zone: the Algo Bot claims one thesis per zone), the candidates per day of capture, the
change, the refusals by reason that grew or shrank the most, and, per strategy over all symbols, the PAR1 simulation of the theses through ``strategy_math.stats``:
structural stop, ladder 1R-4R 40/20/20/20, break-even after 1R, 60 minute entry window, on the capture's own M5 bars. A strategy whose candidate count moves by more
than 50 percent is marked, so the report cannot be read without seeing it.

    python algo-bot/scripts/math1_replay.py --captures DIR --before DIR --after DIR --out report.md
    python algo-bot/scripts/math1_replay.py --selftest
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import strategy_math as sm  # noqa: E402

SYMBOLS = ["XAU", "EURUSD", "GBPUSD", "GBPJPY", "USDJPY"]
ENTRY_WINDOW = 3600
# The two strategies that trade the shared scalp book (ladder 2R then 1R, config auto_algo.strategies.scalping); every other strategy is simulated with the 1R-4R ladder, as strategy_math.py does.
SCALP_BOOK = {"range_scalp", "impulse_retrace"}
BIG = 0.5  # a candidate count that moves by more than this fraction is flagged


def load_candidates(path: Path) -> list[dict]:
  """The payloads of an envelopes file, one per (strategy, direction, created_at)."""
  seen: dict[tuple, dict] = {}
  if not path.exists():
    return []
  for line in path.read_text(encoding="utf-8").splitlines():
    if line.strip():
      p = json.loads(line)["payload"]
      seen[(p["strategy"], p["direction"], int(p["created_at"]))] = p
  return [seen[k] for k in sorted(seen, key=lambda k: k[2])]


def theses(payloads: list[dict]) -> dict[str, dict[str, dict]]:
  """strategy -> thesis key -> the first payload of that thesis."""
  out: dict[str, dict[str, dict]] = defaultdict(dict)
  for p in payloads:
    out[p["strategy"]].setdefault(sm.thesis_of(p), p)
  return out


def load_refusals(path: Path) -> dict[tuple[str, str], int]:
  out: dict[tuple[str, str], int] = defaultdict(int)
  if not path.exists():
    return out
  for line in path.read_text(encoding="utf-8").splitlines():
    if line.strip():
      r = json.loads(line)
      out[(r["strategy"], r["reason"])] += int(r["n"])
  return out


# The PAR1 simulation prices the spread as one constant in price units (par1_study.SPREAD = 0.30, XAU). Another symbol is priced with its calibrated spread
# (config/instruments.yml price_scale.calibrated_spread_pips x its pip) so its R is not the XAU spread divided by a 0.0001 stop.
PIP = {"XAU": 0.1, "EURUSD": 0.0001, "GBPUSD": 0.0001, "GBPJPY": 0.01, "USDJPY": 0.01}
CALIBRATED_SPREAD_PIPS = {"XAU": 1.0, "EURUSD": 0.0, "GBPUSD": 0.0, "GBPJPY": 1.0, "USDJPY": 0.0}


def spread_price(symbol: str) -> float:
  return sm.study.SPREAD if symbol == "XAU" else CALIBRATED_SPREAD_PIPS[symbol] * PIP[symbol]


def simulate_all(bars: list[list[float]], by_thesis: dict[str, dict[str, dict]]) -> dict[str, list[float]]:
  """strategy -> R of every filled thesis."""
  out: dict[str, list[float]] = defaultdict(list)
  for strategy, items in by_thesis.items():
    for p in sorted(items.values(), key=lambda x: int(x["created_at"])):
      e = p["entry"]
      setup = sm.study.Setup("go", strategy, strategy, p["direction"], int(p["created_at"]) + 300, int(p["expires_at"]), float(e["low"]), float(e["high"]),
                             float(p["invalidation"]["price"]), strategy in SCALP_BOOK)
      trade = sm.study.simulate(setup, bars, ENTRY_WINDOW)
      if trade.filled:
        out[strategy].append(float(trade.net_r))
  return out


def pct(before: int, after: int) -> str:
  if before == 0:
    return "new" if after else "0"
  return f"{100 * (after - before) / before:+.0f}%"


def flagged(before: int, after: int) -> bool:
  return (before == 0 and after > 0) or (before > 0 and abs(after - before) / before > BIG)


def run(captures: Path, before: Path, after: Path) -> str:
  rows: list[dict] = []
  r_before: dict[str, list[float]] = defaultdict(list)
  r_after: dict[str, list[float]] = defaultdict(list)
  refusal_delta: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0]))
  days: dict[str, float] = {}
  for symbol in SYMBOLS:
    cap = json.loads((captures / f"{symbol}.json").read_text(encoding="utf-8"))
    bars = cap["timeframes"]["M5"]
    days[symbol] = (bars[-1][0] - bars[0][0]) / 86400
    tb, ta = theses(load_candidates(before / f"{symbol}.jsonl")), theses(load_candidates(after / f"{symbol}.jsonl"))
    original = sm.study.SPREAD
    sm.study.SPREAD = spread_price(symbol)
    try:
      for th, acc in ((tb, r_before), (ta, r_after)):
        for strategy, values in simulate_all(bars, th).items():
          acc[strategy] += values
    finally:
      sm.study.SPREAD = original
    for strategy in sorted(set(tb) | set(ta)):
      rows.append({"symbol": symbol, "strategy": strategy, "before": len(tb.get(strategy, {})), "after": len(ta.get(strategy, {})), "days": days[symbol]})
    for (strategy, reason), n in load_refusals(before / f"{symbol}.refusals.jsonl").items():
      refusal_delta[strategy][reason][0] += n
    for (strategy, reason), n in load_refusals(after / f"{symbol}.refusals.jsonl").items():
      refusal_delta[strategy][reason][1] += n
  lines = ["# PR-MATH1 replay: before and after", "",
           "The same five captures (1 Sep to 15 Dec 2026, H1 from 2 Aug), master against this branch. A candidate is one thesis (one structural zone); per day is over the days of M5 capture.",
           "Rows whose candidate count moves by more than 50 percent are marked `**`.", ""]
  lines += ["## Candidates by strategy and symbol", "", "| strategy | symbol | before | after | per day before | per day after | change | |", "|---|---|---|---|---|---|---|---|"]
  for r in sorted(rows, key=lambda x: (x["strategy"], x["symbol"])):
    lines.append(f"| {r['strategy']} | {r['symbol']} | {r['before']} | {r['after']} | {r['before'] / r['days']:.2f} | {r['after'] / r['days']:.2f} | {pct(r['before'], r['after'])} | {'**' if flagged(r['before'], r['after']) else ''} |")
  totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
  for r in rows:
    totals[r["strategy"]][0] += r["before"]
    totals[r["strategy"]][1] += r["after"]
  lines += ["", "## Candidates by strategy (all symbols)", "", "| strategy | before | after | change | |", "|---|---|---|---|---|"]
  for strategy in sorted(totals):
    b, a = totals[strategy]
    lines.append(f"| {strategy} | {b} | {a} | {pct(b, a)} | {'**' if flagged(b, a) else ''} |")
  lines += ["", "## Refusals by reason (all symbols), the largest movers per strategy", "", "| strategy | reason | before | after |", "|---|---|---|---|"]
  for strategy in sorted(totals):
    movers = sorted(refusal_delta.get(strategy, {}).items(), key=lambda kv: -abs(kv[1][1] - kv[1][0]))[:4]
    for reason, (b, a) in movers:
      if a != b:
        lines.append(f"| {strategy} | {reason} | {b} | {a} |")
  lines += ["", "## PAR1 simulation of the theses (all symbols pooled, R per independent fill; XAU spread 0.30 as PAR1, other symbols their calibrated spread)", "", "```", "before", ""]
  for strategy in sorted(set(r_before) | set(r_after)):
    lines.append(sm.fmt(strategy, sm.stats(r_before.get(strategy, []))))
  lines += ["", "after", ""]
  for strategy in sorted(set(r_before) | set(r_after)):
    lines.append(sm.fmt(strategy, sm.stats(r_after.get(strategy, []))))
  lines += ["", "```", ""]
  return "\n".join(lines)


def selftest() -> None:
  assert pct(0, 0) == "0" and pct(0, 3) == "new" and pct(10, 5) == "-50%"
  assert flagged(10, 4) and flagged(0, 1) and not flagged(10, 12) and not flagged(0, 0)
  payload = lambda s, d, t: {"strategy": s, "direction": d, "created_at": t, "entry": {"low": 1, "high": 2}, "expires_at": t + 100, "invalidation": {"price": 0}}
  assert len(theses([payload("a", "BUY", 1), payload("a", "BUY", 2)])["a"]) == 1  # one thesis per zone
  print("math1_replay selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--captures")
  parser.add_argument("--before")
  parser.add_argument("--after")
  parser.add_argument("--out")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not (args.captures and args.before and args.after and args.out):
    sys.exit("give --captures, --before, --after and --out, or --selftest")
  text = run(Path(args.captures), Path(args.before), Path(args.after))
  Path(args.out).write_text(text, encoding="utf-8")
  print(text)


if __name__ == "__main__":
  main()
