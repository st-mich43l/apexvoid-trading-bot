#!/usr/bin/env python3
"""PR-MATH1 section 3 (report only): do the hand-set ratios separate outcomes?

Read-only research tooling. It changes no strategy and no configuration. The hand-set ratios are the close-strength minimums (0.6 in six strategies), ``confluence_floor``
(1 or 2) and ``minimum_facts`` (2). Each is a gate: a candidate below it is never published, so its outcome cannot be seen in production. This study replays the same captures
with the gates opened (``cmd/replay -set strategy.key=value``: close strengths 0.4, floors 1), so every candidate down to the loosest value exists, and then splits the
candidates by the value each one itself measured (``quality.components``: ``break_close_strength``, ``rejection_close_strength``, ``mss_close_strength``,
``inversion_close_strength``, ``confluence_stars``, ``independent_fact_count``). The zone strategies publish no confluence stars, so their floor is read from the nested replays
at floor 1, 2 and 3.

For each candidate value t it compares the candidates at or above t with those below it: n, win rate (R > 0), mean R, each with a 95% bootstrap interval (2000 resamples,
seeded), the PAR1 simulation of the first fill of every thesis. A value is recommended only where the two mean-R intervals do not overlap and the group above is the better one.
No value is changed by this study.

    python algo-bot/scripts/math1_ratios.py --captures DIR --loose DIR --base DIR [--floor3 DIR] --out report.md
    python algo-bot/scripts/math1_ratios.py --selftest
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import math1_replay as mr  # noqa: E402
import strategy_math as sm  # noqa: E402

SEED = 20261217
RESAMPLES = 2000
CLOSE_STRENGTH = {
  "break_retest": ["break_close_strength", "rejection_close_strength"],
  "confluence_zone": ["rejection_close_strength"],
  "crt": ["mss_close_strength"],
  "ifvg": ["inversion_close_strength"],
}
CANDIDATES = [0.4, 0.5, 0.6, 0.7]
ZONE_STRATEGIES = ["supply", "demand", "order_block", "fvg"]


def interval(values: list[float], rng: random.Random, statistic) -> tuple[float, float]:
  n = len(values)
  draws = sorted(statistic([values[rng.randrange(n)] for _ in range(n)]) for _ in range(RESAMPLES))
  return draws[int(0.025 * RESAMPLES)], draws[int(0.975 * RESAMPLES) - 1]


def mean(v: list[float]) -> float:
  return sum(v) / len(v)


def win(v: list[float]) -> float:
  return sum(x > 0 for x in v) / len(v)


def describe(values: list[float], rng: random.Random) -> dict:
  if len(values) < sm.MINIMUM_N:
    return {"n": len(values), "ok": False}
  lo, hi = interval(values, rng, mean)
  wlo, whi = interval(values, rng, win)
  return {"n": len(values), "ok": True, "win": win(values), "win_ci": (wlo, whi), "mean": mean(values), "ci": (lo, hi)}


def cell(d: dict) -> str:
  if not d["ok"]:
    return f"n={d['n']} (under {sm.MINIMUM_N})"
  return f"n={d['n']} win {100 * d['win']:.0f}% [{100 * d['win_ci'][0]:.0f},{100 * d['win_ci'][1]:.0f}] mean {d['mean']:+.2f}R [{d['ci'][0]:+.2f},{d['ci'][1]:+.2f}]"


def verdict(above: dict, below: dict) -> str:
  if not (above["ok"] and below["ok"]):
    return "too few"
  if above["ci"][0] > below["ci"][1]:
    return "ABOVE IS BETTER (intervals do not overlap)"
  if below["ci"][0] > above["ci"][1]:
    return "BELOW IS BETTER (intervals do not overlap)"
  return "no separation"


def fills(replay_dir: Path, captures: Path) -> list[dict]:
  """One row per thesis fill: strategy, symbol, net R, and the candidate's own measures."""
  rows = []
  for symbol in mr.SYMBOLS:
    cap = json.loads((captures / f"{symbol}.json").read_text(encoding="utf-8"))
    bars = cap["timeframes"]["M5"]
    original = sm.study.SPREAD
    sm.study.SPREAD = mr.spread_price(symbol)
    try:
      seen: set[tuple[str, str]] = set()
      for p in mr.load_candidates(replay_dir / f"{symbol}.jsonl"):
        key = (p["strategy"], sm.thesis_of(p))
        if key in seen:
          continue
        seen.add(key)
        e = p["entry"]
        setup = sm.study.Setup("go", p["strategy"], p["strategy"], p["direction"], int(p["created_at"]) + 300, int(p["expires_at"]), float(e["low"]), float(e["high"]),
                               float(p["invalidation"]["price"]), p["strategy"] in mr.SCALP_BOOK)
        trade = sm.study.simulate(setup, bars, mr.ENTRY_WINDOW)
        if trade.filled:
          rows.append({"strategy": p["strategy"], "symbol": symbol, "r": float(trade.net_r), "m": (p.get("quality") or {}).get("components") or {}})
    finally:
      sm.study.SPREAD = original
  return rows


def split(rows: list[dict], strategy: str, measure: str, cut: float, rng: random.Random) -> tuple[dict, dict]:
  have = [r for r in rows if r["strategy"] == strategy and measure in r["m"]]
  above = [r["r"] for r in have if r["m"][measure] >= cut - 1e-9]
  below = [r["r"] for r in have if r["m"][measure] < cut - 1e-9]
  return describe(above, rng), describe(below, rng)


def run(captures: Path, loose: Path, base: Path, floor3: Path | None) -> str:
  rng = random.Random(SEED)
  rows = fills(loose, captures)
  lines = ["# PR-MATH1 section 3: do the hand-set ratios separate outcomes?", "",
           "Report only; no value is changed. Gates opened on the same five captures (close strengths 0.4, confluence floors 1), candidates split by the value each measured.",
           "Outcome: PAR1 simulation of the first fill of every thesis (1R-4R ladder 40/20/20/20, scalp book 2R/1R for range_scalp and impulse_retrace, break-even after 1R, 60 minute entry window).",
           "Intervals are 95% bootstrap (2000 resamples). A value is recommended only where the mean-R intervals do not overlap.", ""]
  lines += ["## Close strength", "", "| strategy | measure | at or above | n,win,mean at or above | n,win,mean below | verdict |", "|---|---|---|---|---|---|"]
  recommended = []
  for strategy, measures in CLOSE_STRENGTH.items():
    for measure in measures:
      for cut in CANDIDATES:
        a, b = split(rows, strategy, measure, cut, rng)
        v = verdict(a, b)
        if v.startswith("ABOVE") or v.startswith("BELOW"):
          recommended.append((strategy, measure, cut, v))
        lines.append(f"| {strategy} | {measure} | {cut} | {cell(a)} | {cell(b)} | {v} |")
  lines += ["", "round_number and asia_range publish no close-strength measure and trade a handful of setups: nothing to split.", ""]
  lines += ["## Confluence floor (strategies that publish `confluence_stars`)", "", "| strategy | floor | stars at or above | stars below | verdict |", "|---|---|---|---|---|"]
  for strategy in ("break_retest", "confluence_zone", "ifvg"):
    for floor in (1, 2, 3):
      a, b = split(rows, strategy, "confluence_stars", floor, rng)
      v = verdict(a, b)
      if v.startswith("ABOVE") or v.startswith("BELOW"):
        recommended.append((strategy, "confluence_stars", floor, v))
      lines.append(f"| {strategy} | {floor} | {cell(a)} | {cell(b)} | {v} |")
  if floor3 is not None:
    r1, r2, r3 = rows, fills(base, captures), fills(floor3, captures)
    lines += ["", "## Confluence floor of the zone strategies (nested replays: floor 1, 2 and 3)", "",
              "| strategy | floor | candidates at floor | candidates below floor (the stars that floor removes) | verdict |", "|---|---|---|---|---|"]
    for strategy in ZONE_STRATEGIES:
      sets = {1: [r["r"] for r in r1 if r["strategy"] == strategy], 2: [r["r"] for r in r2 if r["strategy"] == strategy], 3: [r["r"] for r in r3 if r["strategy"] == strategy]}
      for floor, removed_by in ((2, 1), (3, 2)):
        above = describe(sets[floor], rng)
        # the candidates the floor removes are those of the looser replay that the stricter one did not publish: compare by count, and by the mean of the difference
        below_values = list(sets[removed_by])
        for value in sets[floor]:
          if value in below_values:
            below_values.remove(value)
        below = describe(below_values, rng)
        v = verdict(above, below)
        if v.startswith("ABOVE") or v.startswith("BELOW"):
          recommended.append((strategy, "confluence_floor", floor, v))
        lines.append(f"| {strategy} | {floor} | {cell(above)} | {cell(below)} | {v} |")
  lines += ["", "## minimum_facts (confluence_zone)", "", "| facts at or above | n,win,mean | below | verdict |", "|---|---|---|---|"]
  for cut in (2, 3):
    a, b = split(rows, "confluence_zone", "independent_fact_count", cut, rng)
    lines.append(f"| {cut} | {cell(a)} | {cell(b)} | {verdict(a, b)} |")
  lines += ["", "## Recommendation", ""]
  if recommended:
    lines += [f"- {s} `{m}` {c}: {v}" for s, m, c, v in recommended]
  else:
    lines += ["No value is separated by its outcomes at these sample sizes (no pair of mean-R intervals is disjoint): nothing is recommended, and no ratio is changed."]
  return "\n".join(lines) + "\n"


def selftest() -> None:
  rng = random.Random(1)
  assert not describe([1.0] * 3, rng)["ok"]
  d = describe([1.0, -1.0] * 10, rng)
  assert d["ok"] and abs(d["mean"]) < 1e-9 and d["ci"][0] < 0 < d["ci"][1] and abs(d["win"] - 0.5) < 1e-9
  hi, lo = describe([1.0] * 20, rng), describe([-1.0] * 20, rng)
  assert verdict(hi, lo).startswith("ABOVE") and verdict(lo, hi).startswith("BELOW") and verdict(d, d) == "no separation" and verdict(hi, {"ok": False, "n": 2}) == "too few"
  rows = [{"strategy": "s", "r": 1.0, "m": {"x": 0.7}}] * 10 + [{"strategy": "s", "r": -1.0, "m": {"x": 0.3}}] * 10
  a, b = split(rows, "s", "x", 0.5, rng)
  assert a["n"] == 10 and b["n"] == 10 and a["mean"] == 1.0 and b["mean"] == -1.0
  print("math1_ratios selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--captures")
  parser.add_argument("--loose")
  parser.add_argument("--base")
  parser.add_argument("--floor3")
  parser.add_argument("--out")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not (args.captures and args.loose and args.base and args.out):
    sys.exit("give --captures, --loose, --base and --out, or --selftest")
  text = run(Path(args.captures), Path(args.loose), Path(args.base), Path(args.floor3) if args.floor3 else None)
  Path(args.out).write_text(text, encoding="utf-8")
  print(text)


if __name__ == "__main__":
  main()
