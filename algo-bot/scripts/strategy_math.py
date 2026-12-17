#!/usr/bin/env python3
"""The same statistics for every strategy: how much of a strategy's R record is skill, how much is luck, and how many trades it would take to know.

Read-only research tooling. It changes no strategy and no configuration. Input is either

  * the Analysis Engine replay: every strategy of ``config/`` replayed over the repository's XAU captures with ``cmd/replay`` and simulated on the capture's M5 bars with the PAR1
    simulation (structural stop, ladder 1R-4R 40/20/20/20, break-even after 1R, 60 minute entry window), or
  * ``--rows rows.json``: settled trades, a list of ``{"strategy": ..., "thesis": ..., "net_r": ...}`` (for example the broker-deal rows FXR1 reads).

One trade per THESIS. The replay opportunity id changes with every touch and confirmation of one zone, so a zone re-signalled eight times is eight rows but one trade (the Algo Bot claims one
thesis per structural zone). Counting the duplicates inflates n, and so the confidence; the first fill of a thesis is the trade, the rest are dropped.

For each strategy, with r_1..r_n the R of its independent fills:

  win rate        p = k/n with the Wilson 95% interval  (p + z^2/2n +- z sqrt(p(1-p)/n + z^2/4n^2)) / (1 + z^2/n)
  expectancy      m = mean(r), s = sd(r), standard error se = s / sqrt(n)
  t statistic     t = m / se, one-sided p-value P(T_{n-1} >= t) for "the mean is above zero" and its mirror "below zero"
  interval        m +- t_{0.975, n-1} se
  posterior       with a prior N(0, tau^2) on the true mean (tau = 0.5R: most strategies are worth little), the posterior is normal with
                  precision 1/tau^2 + n/s^2 and mean (n m / s^2) / precision; P(true mean < 0) is read from it
  trades needed   n* = ((z_{0.975} + z_{0.80}) s / delta)^2 for a true mean of delta = 0.25R at 5% error and 80% power
  Kelly           f* = m / s^2 of equity per 1R (the growth-optimal risk when the R distribution is roughly normal); a negative m means no risk
  minimum         fewer than 8 independent fills: the counts are shown and nothing else is computed
  verdict         "negative" when P(true mean < 0) >= 0.90, "positive" when <= 0.10 and the lower interval bound is above zero, else "unknown" (n too small to say)

    go build -o /tmp/replay ./analysis-engine/cmd/replay        (from the repository root)
    python algo-bot/scripts/strategy_math.py --replay /tmp/replay --out /tmp/strategy_math
    python algo-bot/scripts/strategy_math.py --rows rows.json
    python algo-bot/scripts/strategy_math.py --selftest
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import par1_study as study  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
ENTRY_WINDOW = 3600
Z975, Z80 = 1.959964, 0.841621
TAU = 0.5
DELTA = 0.25
NEGATIVE_AT, POSITIVE_AT = 0.90, 0.10
MINIMUM_N = 8  # below this the sample standard deviation is itself noise (two equal trades give sd 0 and an infinite t): no verdict, no Kelly


def normal_cdf(x: float) -> float:
  return 0.5 * math.erfc(-x / math.sqrt(2))


def t_cdf(x: float, df: int) -> float:
  """P(T_df <= x) by Simpson integration of the Student density (no scipy in this repository)."""
  if df <= 0:
    raise ValueError("df must be positive")
  if df > 200:
    return normal_cdf(x)
  c = math.exp(math.lgamma((df + 1) / 2) - math.lgamma(df / 2)) / math.sqrt(df * math.pi)
  pdf = lambda u: c * (1 + u * u / df) ** (-(df + 1) / 2)
  a, b, steps = 0.0, abs(x), 2000
  h = (b - a) / steps
  total = pdf(a) + pdf(b) + sum((4 if i % 2 else 2) * pdf(a + i * h) for i in range(1, steps))
  half = total * h / 3
  return 0.5 + half if x >= 0 else 0.5 - half


def t_quantile(p: float, df: int) -> float:
  lo, hi = -50.0, 50.0
  for _ in range(80):
    mid = (lo + hi) / 2
    if t_cdf(mid, df) < p:
      lo = mid
    else:
      hi = mid
  return (lo + hi) / 2


def wilson(k: int, n: int, z: float = Z975) -> tuple[float, float]:
  if n == 0:
    return 0.0, 1.0
  p = k / n
  centre = p + z * z / (2 * n)
  spread = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
  denom = 1 + z * z / n
  return (centre - spread) / denom, (centre + spread) / denom


def stats(r: list[float]) -> dict:
  n = len(r)
  out = {"n": n, "wins": sum(x > 0 for x in r), "net_r": round(sum(r), 2)}
  out["win_lo"], out["win_hi"] = (round(v, 3) for v in wilson(out["wins"], n))
  if n < MINIMUM_N:
    return {**out, "mean": r[0] if n else 0.0, "sd": None, "se": None, "t": None, "p_above": None, "p_below": None, "ci": None, "p_negative": None, "needed": None, "kelly": None, "verdict": "unknown"}
  m = sum(r) / n
  s = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
  s = max(s, 1e-9)
  se = s / math.sqrt(n)
  t = m / se
  tq = t_quantile(0.975, n - 1)
  precision = 1 / TAU**2 + n / s**2
  post_mean = (n * m / s**2) / precision
  p_neg = normal_cdf((0 - post_mean) * math.sqrt(precision))
  verdict = "negative" if p_neg >= NEGATIVE_AT else "positive" if p_neg <= POSITIVE_AT and m - tq * se > 0 else "unknown"
  return {**out, "mean": m, "sd": s, "se": se, "t": t, "p_above": 1 - t_cdf(t, n - 1), "p_below": t_cdf(t, n - 1), "ci": (m - tq * se, m + tq * se),
          "p_negative": p_neg, "needed": math.ceil(((Z975 + Z80) * s / DELTA) ** 2), "kelly": max(0.0, m / s**2), "verdict": verdict}


def fmt(name: str, s: dict) -> str:
  if s["sd"] is None:
    return f"{name:18s} n={s['n']:3d}  fewer than {MINIMUM_N} independent fills: not enough to say anything"
  return (f"{name:18s} n={s['n']:3d} win {100*s['wins']/s['n']:4.0f}% [{100*s['win_lo']:.0f},{100*s['win_hi']:.0f}]  mean {s['mean']:+.2f}R sd {s['sd']:.2f}  95% [{s['ci'][0]:+.2f},{s['ci'][1]:+.2f}]  "
          f"t {s['t']:+.2f} p(mean<0) {s['p_negative']:.2f}  need n={s['needed']:4d} for {DELTA}R  Kelly {100*s['kelly']:.0f}%  -> {s['verdict']}")


def one_per_thesis(rows: list[dict]) -> dict[str, list[float]]:
  """The first row of every (strategy, thesis), in time order; a row without a fill (net_r None) does not count."""
  seen: set[tuple[str, str]] = set()
  out: dict[str, list[float]] = defaultdict(list)
  for row in sorted(rows, key=lambda x: x.get("created", 0)):
    if row.get("net_r") is None:
      continue
    key = (row["strategy"], row["thesis"])
    if key in seen:
      continue
    seen.add(key)
    out[row["strategy"]].append(float(row["net_r"]))
  return out


def thesis_of(p: dict) -> str:
  s = p.get("structure") or {}
  if s:
    return f"{p['direction']}:{s.get('timeframe')}:{s.get('formed_at')}:{round(float(s.get('low', 0)), 1)}:{round(float(s.get('high', 0)), 1)}"
  return f"{p['direction']}:{round(float(p['entry']['low']), 0)}:{round(float(p['entry']['high']), 0)}"


def replay_rows(replay: str, config: Path, captures: list[str], work: Path) -> list[dict]:
  work.mkdir(parents=True, exist_ok=True)
  best: dict[tuple, tuple[str, dict]] = {}
  data = {}
  for capture in captures:
    cap = json.loads(Path(capture).read_text(encoding="utf-8"))
    if "M5" not in cap.get("timeframes", {}):
      continue
    data[capture] = cap
    target = work / (Path(capture).stem + ".jsonl")
    done = subprocess.run([replay, "-capture", capture, "-config", str(config), "-envelopes-out", str(target)], capture_output=True, text=True, timeout=900, check=False)
    if done.returncode != 0:
      print(f"skipped {Path(capture).name}: {done.stderr.strip()[-120:]}", file=sys.stderr)
      continue
    end = cap["timeframes"]["M5"][-1][0]
    for line in target.read_text(encoding="utf-8").splitlines():
      if not line.strip():
        continue
      p = json.loads(line)["payload"]
      key = (p["strategy"], p["direction"], int(p["created_at"]))
      if key not in best or end > data[best[key][0]]["timeframes"]["M5"][-1][0]:
        best[key] = (capture, p)
  rows = []
  for (strategy, direction, created), (capture, p) in sorted(best.items(), key=lambda kv: kv[0][2]):
    e = p["entry"]
    setup = study.Setup("go", strategy, strategy, direction, created + 300, int(p["expires_at"]), float(e["low"]), float(e["high"]), float(p["invalidation"]["price"]), False)
    trade = study.simulate(setup, data[capture]["timeframes"]["M5"], ENTRY_WINDOW)
    rows.append({"strategy": strategy, "thesis": thesis_of(p), "created": created, "net_r": trade.net_r if trade.filled else None})
  return rows


def report(rows: list[dict]) -> str:
  per = one_per_thesis(rows)
  raw = defaultdict(int)
  for row in rows:
    if row.get("net_r") is not None:
      raw[row["strategy"]] += 1
  lines = ["strategy           (independent fills; raw fills before the one-per-thesis rule in brackets)", ""]
  for name in sorted(per, key=lambda k: -len(per[k])):
    lines.append(fmt(name, stats(per[name])) + f"   [raw {raw[name]}]")
  allr = [x for v in per.values() for x in v]
  lines += ["", fmt("ALL STRATEGIES", stats(allr))]
  return "\n".join(lines)


def selftest() -> None:
  assert abs(normal_cdf(1.96) - 0.975) < 1e-3
  assert abs(t_cdf(2.228, 10) - 0.975) < 1e-3, t_cdf(2.228, 10)
  assert abs(t_quantile(0.975, 10) - 2.228) < 2e-3
  assert abs(t_cdf(0, 5) - 0.5) < 1e-9 and abs(t_cdf(-1.3, 7) + t_cdf(1.3, 7) - 1) < 1e-9
  lo, hi = wilson(5, 10)
  assert abs(lo - 0.237) < 2e-3 and abs(hi - 0.763) < 2e-3, (lo, hi)
  assert wilson(0, 0) == (0.0, 1.0)
  # a clearly negative record is called negative, a clearly positive one positive, a short one unknown
  losers = stats([-1.0] * 12 + [0.35] * 3)
  assert losers["verdict"] == "negative" and losers["kelly"] == 0.0, losers
  winners = stats([1.2, 0.9, 1.4, -1.0, 1.1, 0.8, 1.3, 1.0, 0.7, 1.2, 1.5, -1.0, 0.9, 1.0, 1.1])
  assert winners["verdict"] == "positive" and winners["kelly"] > 0, winners
  assert stats([-1.0, -1.0, 0.4])["verdict"] == "unknown" and stats([-1.0, -1.0, 0.4])["sd"] is None and stats([0.7, 0.7])["kelly"] is None  # two equal trades are not a certainty
  assert stats([0.5])["verdict"] == "unknown" and stats([])["n"] == 0
  # the sample size formula: sd 0.7, delta 0.25 -> (2.8 * 0.7 / 0.25)^2 = 61.5 for ONE group of the mean test
  sample = [0.7, -0.7] * 5
  assert stats(sample)["needed"] == math.ceil(((Z975 + Z80) * stats(sample)["sd"] / DELTA) ** 2) and 60 < stats(sample)["needed"] < 80
  # one trade per thesis: eight re-signals of one zone are one trade, the first fill
  rows = [{"strategy": "order_block", "thesis": "z1", "created": i, "net_r": -1.0} for i in range(8)] + [{"strategy": "order_block", "thesis": "z2", "created": 9, "net_r": 0.35}, {"strategy": "order_block", "thesis": "z3", "created": 10, "net_r": None}]
  assert one_per_thesis(rows) == {"order_block": [-1.0, 0.35]}
  # an unfilled first signal does not use up the thesis
  assert one_per_thesis([{"strategy": "a", "thesis": "z", "created": 1, "net_r": None}, {"strategy": "a", "thesis": "z", "created": 2, "net_r": 0.5}]) == {"a": [0.5]}
  print("strategy_math selftest OK")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--replay")
  parser.add_argument("--out")
  parser.add_argument("--rows")
  parser.add_argument("--captures", default=str(ROOT / "analysis-engine" / "internal" / "replaycapture" / "testdata" / "*xau*.json"))
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if args.rows:
    rows = json.loads(Path(args.rows).read_text(encoding="utf-8"))
  elif args.replay and args.out:
    captures = sorted(c for c in glob.glob(args.captures) if "htf_swing" not in c)
    rows = replay_rows(args.replay, ROOT / "config" / "apexvoid.yml", captures, Path(args.out))
  else:
    sys.exit("give --rows, or --replay and --out, or --selftest")
  text = report(rows)
  if args.out:
    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / "report.txt").write_text(text, encoding="utf-8")
  print(text)


if __name__ == "__main__":
  main()
