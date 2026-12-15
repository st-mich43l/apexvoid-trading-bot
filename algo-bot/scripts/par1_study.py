#!/usr/bin/env python3
"""PR-PAR1: why does the Go analysis trade worse than the September Python analysis did? Read-only study.

It reads four files and writes only under ``--out``. It opens no database, no Redis and no socket.

  --capture   broker bars of 14-26 Sep (``ctrader-feed --export-bars``, the ``cmd/replay -capture`` format)
  --python    par1_python_replay.py output (TradePlans and StrategyMatches of commit 7a66207)
  --go        ``cmd/replay -capture ... -envelopes-out``
  --refusals  ``cmd/replay -capture ... -refusals-out`` (optional)

Both sides get the same forward simulation on M1:
  entry    the first touch of the entry band before the setup's own expiry (a second view caps both sides alike)
  stop     the published stop; R is the distance from the fill to it
  exits    ladder 1R-4R 40/20/20/20, stop to break-even after TP1; scalps 1R 50%, break-even, 2R
  costs    $0.30 spread per trade; a bar that reaches both stop and target counts as the stop
A target cannot fill on the entry bar. A position still open at the last bar is closed there.

  python par1_study.py --selftest
  python par1_study.py --capture xau.json --python python.json --go go.jsonl --refusals refusals.jsonl --out /tmp/par1
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

SPREAD = 0.30
PIP = 0.1
MATCH_SECONDS = 30 * 60
CAPPED_EXPIRY = 30 * 60
LADDER = ((1, 0.4), (2, 0.2), (3, 0.2), (4, 0.2))
SCALP = ((1, 0.5), (2, 0.5))
GO_SCALPS = {"range_scalp", "impulse_pullback"}
# Python strategy name -> the Go strategy that owns the same idea. "Supply Demand" is split by direction.
NAMES = {
  "Key Level": "key_level",
  "Session Level": "session_level",
  "Demand Zone Reaction": "demand",
  "Supply Zone Reaction": "supply",
  "Order Block": "order_block",
  "FVG": "fvg",
  "iFVG": "ifvg",
  "CRT": "crt",
  "Flip Zone": "flip_zone",
  "Confluence Zone": "confluence_zone",
  "Trendline": "trendline",
  "Range Edge Scalp": "range_scalp",
}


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


@dataclass
class Trade:
  filled: bool = False
  entry: float = 0.0
  net_r: float = 0.0
  outcome: str = "not_filled"
  filled_at: int = 0


def family_of(strategy: str, direction: str) -> str:
  if strategy == "Supply Demand":
    return "demand" if direction == "BUY" else "supply"
  return NAMES.get(strategy, re.sub(r"[^a-z0-9]+", "_", strategy.lower()).strip("_"))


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


def python_setups(data: dict) -> list[Setup]:
  matches = {m["match_id"]: m for m in data["matches"]}
  out = []
  for plan in data["plans"]:
    analysis, entry = plan["analysis"], plan["entry"]
    match = matches.get(plan.get("setup_id")) or {}
    if match:
      low, high = float(match["entry_low"]), float(match["entry_high"])
    elif entry.get("zone_low") is not None:
      low, high = float(entry["zone_low"]), float(entry["zone_high"])
    else:
      prices = [float(leg["price"]) for leg in entry["legs"]]
      low, high = min(prices), max(prices)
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


def go_setups(lines: list[str]) -> list[Setup]:
  out = []
  for line in lines:
    p = json.loads(line)["payload"]
    confluence = (p.get("technical_context") or {}).get("confluence") or {}
    out.append(Setup(
      side="go", strategy=p["strategy"], family=p["strategy"], direction=p["direction"],
      created=int(p["created_at"]), expires=int(p["expires_at"]), low=float(p["entry"]["low"]),
      high=float(p["entry"]["high"]), stop=float(p["invalidation"]["price"]), scalp=p["strategy"] in GO_SCALPS,
      stars=confluence.get("selected_stars"), evidence=[e["code"] for e in p.get("evidence") or []], key=p["id"],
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


def refusals_near(refusals: list[dict], family: str, at: int) -> str:
  seen = Counter()
  for row in refusals:
    if row["strategy"] == family and at - MATCH_SECONDS <= row["at"] <= at + 5 * 60:
      seen[row["reason"]] += row["n"]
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


def study(capture: dict, python: list[Setup], go: list[Setup], refusals: list[dict], start: int, end: int, cap: int | None):
  bars, m5 = capture["timeframes"]["M1"], capture["timeframes"]["M5"]
  bars = [bar for bar in bars if bar[0] < end]
  python = sorted((s for s in python if start <= s.created < end), key=lambda s: s.created)
  go = sorted((s for s in go if start <= s.created < end), key=lambda s: s.created)
  pt = [simulate(s, bars, cap) for s in python]
  gt = [simulate(s, bars, cap) for s in go]
  pairs = match(python, go)
  matched_p, matched_g = {i for i, _ in pairs}, {j for _, j in pairs}
  report = [f"### Totals ({'both sides capped at %d min' % (cap // 60) if cap else 'each side with its own expiry'})", ""]
  sides = {"Python 7a66207": totals(python, pt), "Go now": totals(go, gt)}
  report.append(table(["", *sides], [[k, *(sides[s][k] for s in sides)] for k in next(iter(sides.values()))]))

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
  report += ["", "### Per strategy (net R; ΔR = Go − Python)", "", table(
    ["strategy", "matched", "R py", "R go", "python-only", "R", "go-only", "R", "ΔR"],
    [[n, r["m"], f"{r['mp']:.2f}", f"{r['mg']:.2f}", r["p"], f"{r['pr']:.2f}", r["g"], f"{r['gr']:.2f}", f"{delta[n]:+.2f}"]
     for n, r in sorted(rows.items(), key=lambda item: delta[item[0]])],
  )]

  entry_diff = [(go[j].low + go[j].high - python[i].low - python[i].high) / 2 / PIP for i, j in pairs]
  stop_diff = [abs(gt[j].entry - go[j].stop) / PIP - abs(pt[i].entry - python[i].stop) / PIP
               for i, j in pairs if pt[i].filled and gt[j].filled]
  median = lambda values: round(sorted(values)[len(values) // 2], 1) if values else 0.0
  cross = Counter((python[i].strategy, go[j].strategy) for i, j in pairs)
  report += ["", "### Matched pairs", "",
             f"{len(pairs)} pairs. Median band middle, Go − Python: {median(entry_diff)} pips. Median stop distance, Go − Python: "
             f"{median(stop_diff)} pips (pairs both filled: {len(stop_diff)}). Net R over pairs: Python "
             f"{sum(pt[i].net_r for i, _ in pairs):.2f}, Go {sum(gt[j].net_r for _, j in pairs):.2f}.", "",
             table(["python", "go", "pairs"], [[p, g, n] for (p, g), n in cross.most_common()])]

  cases = []
  for i, j in pairs:
    cases.append((gt[j].net_r - pt[i].net_r, i, j))
  cases += [(-pt[i].net_r, i, None) for i in range(len(python)) if i not in matched_p]
  cases += [(gt[j].net_r, None, j) for j in range(len(go)) if j not in matched_g]
  cases.sort(key=lambda c: (-abs(c[0]), c[1] if c[1] is not None else -1))

  def describe(setup: Setup | None, trade: Trade | None) -> str:
    if setup is None:
      return "—"
    return (f"{setup.strategy} {setup.direction} {setup.low:.2f}–{setup.high:.2f} stop {setup.stop:.2f} ★{setup.stars} "
            f"{trade.outcome} {trade.net_r:+.2f}R · {', '.join(setup.evidence[:4])}")

  top = []
  for d, i, j in cases[:10]:
    p, g = (python[i] if i is not None else None), (go[j] if j is not None else None)
    at = (p or g).created
    refused = refusals_near(refusals, p.family, p.created) if p is not None and g is None else "—"
    top.append([stamp(at), f"{d:+.2f}", describe(p, pt[i] if p else None), describe(g, gt[j] if g else None), refused])
  report += ["", "### Ten largest |ΔR|", "", table(["Sep, UTC", "ΔR", "Python", "Go", "Go refusals in the 30 min before"], top)]

  flips = [i for i, s in enumerate(python) if s.family == "key_level" and flip_retest(s, m5)]
  where = Counter()
  flip_r = Counter()
  for i in flips:
    partner = dict(pairs).get(i)
    label = go[partner].strategy if partner is not None else "no Go setup"
    where[label] += 1
    flip_r[label] += pt[i].net_r
  key_level = [i for i, s in enumerate(python) if s.family == "key_level"]
  report += ["", "### Key Level: retests of a flipped level", "",
             f"Python Key Level setups: {len(key_level)}; on a level that had flipped (M5, 24 h, 2 closes each side): "
             f"{len(flips)}, net {sum(pt[i].net_r for i in flips):+.2f}R. Where Go had them:", "",
             table(["Go strategy", "count", "Python net R"], [[k, n, f"{flip_r[k]:+.2f}"] for k, n in where.most_common()])]
  if flips:
    none = [i for i in flips if dict(pairs).get(i) is None]
    reasons = Counter(refusals_near(refusals, "key_level", python[i].created).split("×")[0] for i in none)
    report += ["", "Leading Key Level refusal reason where Go had no setup: "
               + (", ".join(f"{k} ({n})" for k, n in reasons.most_common(4)) or "—") + "."]

  detail = {
    "python": [asdict(s) | asdict(t) for s, t in zip(python, pt)],
    "go": [asdict(s) | asdict(t) for s, t in zip(go, gt)],
    "pairs": pairs,
  }
  return "\n".join(report), detail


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
  source = Path(__file__).read_text(encoding="utf-8")
  banned = [w for w in ("asyncpg", "psycopg", "redis", "socket", "urllib", "requests", "subprocess")
            if re.search(rf"^\s*(import|from)\s+{w}\b", source, re.M)]
  assert not banned, f"read-only study imports {banned}"
  assert len(re.findall(r"\.write_text\(|\.write_bytes\(|open\([^)]*[\"']w", source.split("def selftest")[0])) == 1
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture")
  parser.add_argument("--python")
  parser.add_argument("--go")
  parser.add_argument("--refusals")
  parser.add_argument("--out")
  parser.add_argument("--start", default="2026-09-21")
  parser.add_argument("--end", default="2026-09-26")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not all((args.capture, args.python, args.go, args.out)):
    sys.exit("--capture, --python, --go and --out are required")
  day = lambda value: int(dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc).timestamp())
  capture = json.loads(Path(args.capture).read_text(encoding="utf-8"))
  python = python_setups(json.loads(Path(args.python).read_text(encoding="utf-8")))
  go = go_setups(Path(args.go).read_text(encoding="utf-8").splitlines())
  refusals = [json.loads(line) for line in Path(args.refusals).read_text(encoding="utf-8").splitlines()] if args.refusals else []
  out = Path(args.out)
  parts = []
  for name, cap in (("own", None), ("capped", CAPPED_EXPIRY)):
    text, detail = study(capture, python, go, refusals, day(args.start), day(args.end), cap)
    parts.append(text)
    write_out(out, f"setups-{name}.json", json.dumps(detail))
  write_out(out, "report.md", "\n\n".join(parts) + "\n")
  print((out / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
  main()
