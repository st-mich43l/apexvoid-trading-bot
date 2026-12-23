#!/usr/bin/env python3
"""PR-FXT1 Part A: how each FX pair moves, what it costs, and which entry / stop / target / break-even / session settings earn money. Read-only research.

Inputs are files only (bars captures from ``ctrader-feed --export-bars``, the Go replay's envelopes, the broker deals export); the study touches no strategy, configuration,
database, network or service and writes nothing but the report it prints.

  A1  how each pair moves     ATR by hour and session, daily and session ranges, variance ratios, the London breakout of the Asia range
  A2  noise and stops         the held-penetration q75 / q90 per pair x frame (and by ATR tercile), in pips and ATR
  A3  costs                   commission + spread per round trip in pips and in R at fixed stops; the pairs and frames above 0.08R at the median stop

  python fxt1_fx_retune.py --selftest
  python fxt1_fx_retune.py moves --capture EURUSD=eurusd.json ... --deals deals.json
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import noise_calibration as nc  # noqa: E402
import par1_broker  # noqa: E402

UTC = dt.timezone.utc
FX = ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY")
PIP = {"EURUSD": 0.0001, "GBPUSD": 0.0001, "USDJPY": 0.01, "GBPJPY": 0.01}
SESSIONS = ("asia", "london", "overlap", "ny", "late")
# the UTC hours of each session: Asia 00-07, London 07-12, London-NY overlap 12-16, NY 16-20, late 20-24
SESSION_HOURS = {"asia": (0, 7), "london": (7, 12), "overlap": (12, 16), "ny": (16, 20), "late": (20, 24)}
CALIBRATED_SPREAD_PIPS = {"EURUSD": 0.0, "GBPUSD": 0.0, "USDJPY": 0.0, "GBPJPY": 0.9}  # config/instruments.yml price_scale.calibrated_spread_pips
STOPS = (10, 15, 20, 25, 30, 40)
COST_FLAG_R = 0.08
LOT_UNITS = 100_000


def session_of_hour(hour: int) -> str:
  return next(name for name, (a, b) in SESSION_HOURS.items() if a <= hour < b)


def hour_of(ts: float) -> int:
  return dt.datetime.fromtimestamp(ts, UTC).hour


def table(header: list[str], rows: list[list]) -> str:
  return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows])


def load_capture(path: str) -> dict[str, list[list[float]]]:
  return json.loads(Path(path).read_text(encoding="utf-8"))["timeframes"]


# ---------------------------------------------------------------------------------------------------------------------------------------- A1

def atr_by_hour(frame: "nc.Frame") -> dict[int, float]:
  """Median Wilder ATR (pips) of the bars that OPENED in each UTC hour."""
  by: dict[int, list[float]] = collections.defaultdict(list)
  for i in range(nc.WARMUP, frame.n):
    if np.isfinite(frame.wilder[i]) and frame.wilder[i] > 0:
      by[hour_of(frame.t[i])].append(frame.wilder[i] / frame.pip)
  return {h: float(np.median(v)) for h, v in sorted(by.items())}


def day_key(ts: float) -> str:
  return dt.datetime.fromtimestamp(ts, UTC).date().isoformat()


def ranges_by_day(h1: "nc.Frame") -> tuple[dict[str, float], dict[str, dict[str, float]]]:
  """The daily range and each session's range (pips) per UTC day, from H1 bars; only days with every H1 bar of the span."""
  days: dict[str, list[int]] = collections.defaultdict(list)
  for i in range(h1.n):
    days[day_key(h1.t[i])].append(i)
  daily, sessions = {}, {}
  for day, idx in days.items():
    if len(idx) < 20:  # a holiday or a gap
      continue
    daily[day] = float((h1.h[idx].max() - h1.l[idx].min()) / h1.pip)
    row = {}
    for name, (a, b) in SESSION_HOURS.items():
      sel = [i for i in idx if a <= hour_of(h1.t[i]) < b]
      if len(sel) == b - a:
        row[name] = float((h1.h[sel].max() - h1.l[sel].min()) / h1.pip)
    sessions[day] = row
  return daily, sessions


def variance_ratio(returns: np.ndarray, q: int) -> float | None:
  """VR(q) of non-overlapping-free (overlapping) q-period sums of one-period returns: Var(sum q) / (q x Var(1)); > 1 trending, < 1 mean-reverting."""
  if len(returns) < 10 * q:
    return None
  v1 = float(np.var(returns, ddof=1))
  if v1 <= 0:
    return None
  sums = np.convolve(returns, np.ones(q), mode="valid")
  return float(np.var(sums, ddof=1) / (q * v1))


def vr_table(h1: "nc.Frame") -> dict[str, dict[int, float | None]]:
  """VR(2/4/8) of H1 log returns, per session of the bar's hour; the sums run inside each session's own consecutive bars so a session never mixes with another."""
  ret = np.diff(np.log(h1.c))
  hours = np.array([hour_of(t) for t in h1.t[1:]])
  out: dict[str, dict[int, float | None]] = {}
  for name in ("all", *SESSIONS):
    mask = np.ones(len(ret), dtype=bool) if name == "all" else np.array([session_of_hour(int(h)) == name for h in hours])
    sel = ret[mask]
    out[name] = {q: variance_ratio(sel, q) for q in (2, 4, 8)}
  return out


def london_breakout(h1: "nc.Frame") -> dict:
  """The share of days where London's first break of the Asia range (00-07 UTC high/low) held: the 12:00 UTC close is beyond the broken edge."""
  by_day: dict[str, list[int]] = collections.defaultdict(list)
  for i in range(h1.n):
    by_day[day_key(h1.t[i])].append(i)
  broke = held = 0
  for idx in by_day.values():
    asia = [i for i in idx if hour_of(h1.t[i]) < 7]
    london = [i for i in idx if 7 <= hour_of(h1.t[i]) < 12]
    if len(asia) < 7 or len(london) < 5:
      continue
    hi, lo = h1.h[asia].max(), h1.l[asia].min()
    side = 0
    for i in london:
      up, down = h1.h[i] > hi, h1.l[i] < lo
      if up != down:
        side = 1 if up else -1
        break
      if up and down:  # a bar through both edges: no clean first break
        side = 0
        break
    if side == 0:
      continue
    broke += 1
    close = h1.c[london[-1]]
    held += (close > hi) if side > 0 else (close < lo)
  return {"days": broke, "held": int(held), "share": (held / broke) if broke else None}


def a1(captures: dict[str, dict[str, list[list[float]]]]) -> str:
  out = ["## A1. How each pair moves", ""]
  for symbol in FX:
    tfs = captures.get(symbol)
    if not tfs:
      continue
    out += [f"### {symbol}", ""]
    hours = {}
    for tf in ("M5", "M15", "H1"):
      if tf in tfs and len(tfs[tf]) > nc.WARMUP + 20:
        hours[tf] = atr_by_hour(nc.Frame(symbol, tf, tfs[tf]))
    rows = []
    for h in range(24):
      rows.append([f"{h:02d}", session_of_hour(h)] + [f"{hours[tf].get(h, float('nan')):.1f}" if tf in hours else "–" for tf in ("M5", "M15", "H1")])
    out += ["Median ATR (pips) of the bars that opened in each UTC hour:", "", table(["UTC hour", "session", "M5", "M15", "H1"], rows), ""]
    h1 = nc.Frame(symbol, "H1", tfs["H1"])
    daily, sessions = ranges_by_day(h1)
    rows = [["day", len(daily), f"{np.median(list(daily.values())):.0f}", f"{np.quantile(list(daily.values()), 0.1):.0f}", f"{np.quantile(list(daily.values()), 0.9):.0f}"]]
    for name in SESSIONS:
      vals = [s[name] for s in sessions.values() if name in s]
      if vals:
        rows.append([name, len(vals), f"{np.median(vals):.0f}", f"{np.quantile(vals, 0.1):.0f}", f"{np.quantile(vals, 0.9):.0f}"])
    out += ["Range (pips) per UTC day and session, from H1 bars:", "", table(["span", "days", "median", "p10", "p90"], rows), ""]
    vr = vr_table(h1)
    rows = [[name] + [("–" if vr[name][q] is None else f"{vr[name][q]:.2f}") for q in (2, 4, 8)] for name in ("all", *SESSIONS)]
    out += ["H1 variance ratio (> 1 trending, < 1 mean-reverting):", "", table(["session", "VR(2)", "VR(4)", "VR(8)"], rows), ""]
    lb = london_breakout(h1)
    out += [f"London breakout of the Asia range: {lb['days']} days with a clean first break, {lb['held']} held to 12:00 UTC ({'–' if lb['share'] is None else format(lb['share'], '.0%')}).", ""]
  return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------------------------------- A2 (noise)

def news_effect(captures: dict[str, dict[str, list[list[float]]]], events: list[tuple[int, str]]) -> str:
  """M5 range (pips) in the hour of a high-impact timed event of either currency of the pair, against the same UTC hour of the day on days without one. The calendar the event
  cluster guard reads is the ``events`` table; it holds the days since it was first filled only, so this covers that span and no more."""
  if not events:
    return "### News hours\n\nThe calendar (the `events` table the event cluster guard reads) was not supplied: skipped.\n"
  first = min(t for t, _ in events)
  rows = []
  for symbol in FX:
    bars = [b for b in (captures.get(symbol) or {}).get("M5", []) if b[0] >= first - 86400]
    if not bars:
      continue
    pair = {symbol[:3], symbol[3:]}
    mine = {t - t % 3600 for t, c in events if c in pair}
    calm: dict[int, list[float]] = collections.defaultdict(list)
    near: list[tuple[int, float]] = []
    for b in bars:
      width = (b[2] - b[3]) / PIP[symbol]
      hour_start = b[0] - b[0] % 3600
      (near.append((hour_of(b[0]), width)) if hour_start in mine else calm[hour_of(b[0])].append(width))
    usable = [(h, w) for h, w in near if calm.get(h)]
    if not usable:
      continue
    ratio = float(np.mean([w / np.mean(calm[h]) for h, w in usable]))
    rows.append([symbol, len(mine), len(usable), f"{np.mean([w for _, w in usable]):.1f}", f"{np.mean([np.mean(calm[h]) for h, _ in usable]):.1f}", f"{ratio:.2f}x"])
  return "\n".join(["### News hours", "", f"High-impact timed events in the calendar: {len(events)}, from {dt.datetime.fromtimestamp(first, UTC):%d %b %Y} (the table is that young; "
                     "nothing earlier exists to read). M5 range in the hour of an event of either currency of the pair, against the same hour of the day without one:", "",
                     table(["pair", "event hours", "M5 bars", "mean range pips", "same hours, no event", "ratio"], rows), ""])


def noise_quantiles(captures: dict[str, dict[str, list[list[float]]]], until: float | None = None) -> dict[str, dict[str, dict[str, float]]]:
  """q75 / q90 of the held penetration in pips per pair x frame, from the bars that closed before ``until`` (a timestamp; None = all). The grid cuts them on D only."""
  out: dict = {}
  for symbol in FX:
    tfs = captures.get(symbol) or {}
    for tf in ("M5", "M15", "H1"):
      bars = [b for b in tfs.get(tf, []) if until is None or b[0] < until]
      if len(bars) < nc.WARMUP + 2 * nc.HOLD_BARS:
        continue
      f = nc.Frame(symbol, tf, bars)
      held = nc.level_events(f)["held"]
      if len(held) < 20:
        continue
      pips = np.array(held.rows, dtype=float)[:, 0] / f.pip
      out.setdefault(symbol, {})[tf] = {"q75": float(np.quantile(pips, 0.75)), "q90": float(np.quantile(pips, 0.9)), "n": len(held)}
  return out


def a2_noise(captures: dict[str, dict[str, list[list[float]]]]) -> str:
  out = ["## A2. Noise and stops (held-penetration q75 / q90)", "",
         "A level that held: a confirmed fractal swing wicked through and closed back within 3 bars without a close through it for 12 bars (MATH1's definition, `noise_calibration.py`). "
         "The distance is the wick beyond the level.", ""]
  rows, tercile_rows = [], []
  for symbol in FX:
    tfs = captures.get(symbol) or {}
    for tf in ("M5", "M15", "H1"):
      if tf not in tfs or len(tfs[tf]) < nc.WARMUP + 2 * nc.HOLD_BARS:
        continue
      f = nc.Frame(symbol, tf, tfs[tf])
      held = nc.level_events(f)["held"]
      if len(held) < 20:
        rows.append([symbol, tf, len(held), "–", "–", "–", "–", f"{np.median(f.wilder[nc.WARMUP:]) / f.pip:.1f}"])
        continue
      arr = np.array(held.rows, dtype=float)
      pips = arr[:, 0] / f.pip
      atr = arr[:, 1]
      rows.append([symbol, tf, len(held), f"{np.quantile(pips, 0.75):.1f}", f"{np.quantile(pips, 0.9):.1f}", f"{np.quantile(arr[:, 0] / atr, 0.75):.2f}",
                   f"{np.quantile(arr[:, 0] / atr, 0.9):.2f}", f"{np.median(atr) / f.pip:.1f}"])
      t = nc.terciles(f, {"held": held})
      if "low" in t:
        tercile_rows.append([symbol, tf] + [f"{t[k]['q90_atr']:.2f} ATR ({t[k]['q90_atr'] * t[k]['atr_pips']:.1f} pips, n={t[k]['n']})" for k in ("low", "mid", "high")])
  out += [table(["pair", "frame", "n", "q75 pips", "q90 pips", "q75 ATR", "q90 ATR", "median ATR pips"], rows), "",
          "q90 by ATR tercile (the bars split in three by their frame's ATR):", "", table(["pair", "frame", "low ATR", "mid ATR", "high ATR"], tercile_rows), ""]
  return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------------------------------- A3

FX_SYMBOL_IDS = {1: "EURUSD", 2: "GBPUSD", 4: "USDJPY", 7: "GBPJPY"}  # read off the price level of the deals export (1.12 / 1.32 / 158 / 209)


def commission_per_lot(deals: dict) -> dict[str, dict]:
  """The broker's commission in USD per lot per side, from the deal records of each FX pair (``commission`` is in 1/10^money_digits of the account currency; volume in
  1/100 of a unit). Opening and closing deals separately, so a difference between the sides would show."""
  out = {}
  for sid, symbol in FX_SYMBOL_IDS.items():
    rows = [d for d in deals["deals"] if d["symbol_id"] == sid]
    if not rows:
      continue
    sides = {}
    for name, picked in (("open", [d for d in rows if "close" not in d]), ("close", [d for d in rows if "close" in d])):
      volume = sum(d["filled_volume"] for d in picked)
      money = sum(abs(d["commission"]) / 10 ** d.get("money_digits", 2) for d in picked)
      sides[name] = money / (volume / 100 / LOT_UNITS) if volume else float("nan")
    price = float(np.median([d["price"] for d in rows]))
    out[symbol] = {"open": sides["open"], "close": sides["close"], "deals": len(rows), "price": price}
  return out


def pip_value_usd_per_lot(symbol: str, usdjpy: float) -> float:
  """USD per pip per standard lot: 10 for the USD-quoted pairs; JPY-quoted pairs are 1000 JPY converted at USDJPY."""
  return 10.0 if symbol in ("EURUSD", "GBPUSD") else 1000.0 / usdjpy


def costs(deals: dict) -> dict[str, dict]:
  per_lot = commission_per_lot(deals)
  usdjpy = per_lot.get("USDJPY", {}).get("price", 150.0)
  out = {}
  for symbol in FX:
    if symbol not in per_lot:
      continue
    c = per_lot[symbol]
    round_trip_usd = c["open"] + c["close"]
    pips = round_trip_usd / pip_value_usd_per_lot(symbol, usdjpy)
    out[symbol] = {"commission_usd_per_lot_round_trip": round_trip_usd, "commission_pips": pips, "spread_pips": CALIBRATED_SPREAD_PIPS[symbol],
                   "total_pips": pips + CALIBRATED_SPREAD_PIPS[symbol], "deals": c["deals"]}
  return out


def a3(deals: dict, medians: dict[str, dict[str, float]]) -> str:
  c = costs(deals)
  out = ["## A3. Costs", "",
         "Commission is the broker's own: the deal records' `commission` over the volume of each side, per lot; the round trip is both sides. The pip value is $10/lot for EURUSD and GBPUSD and "
         "1,000 JPY converted at the USDJPY price of the export for the JPY pairs. The spread is the calibrated one in `config/instruments.yml` (0 on the raw account; GBPJPY 0.9 pip); archived quotes "
         "are not in the repo.", ""]
  rows = [[s, c[s]["deals"], f"${c[s]['commission_usd_per_lot_round_trip']:.2f}", f"{c[s]['commission_pips']:.2f}", f"{c[s]['spread_pips']:.2f}", f"{c[s]['total_pips']:.2f}"] for s in FX if s in c]
  out += [table(["pair", "deals", "commission $/lot round trip", "commission pips", "spread pips", "total pips"], rows), ""]
  rows = [[s] + [f"{c[s]['total_pips'] / stop:.3f}" for stop in STOPS] for s in FX if s in c]
  out += ["Cost as R at a stop of N pips (cost / stop):", "", table(["pair"] + [f"{n} pips" for n in STOPS], rows), ""]
  if medians:
    rows, flagged = [], []
    for symbol in FX:
      for tf, stop in sorted(medians.get(symbol, {}).items()):
        r = c[symbol]["total_pips"] / stop if symbol in c and stop else float("nan")
        rows.append([symbol, tf, f"{stop:.1f}", f"{r:.3f}", "**FLAG**" if r > COST_FLAG_R else ""])
        if r > COST_FLAG_R:
          flagged.append(f"{symbol} {tf}")
    out += [f"Cost at the median structural stop of each pair x structure frame (flag above {COST_FLAG_R}R):", "", table(["pair", "frame", "median stop pips", "cost R", ""], rows), "",
            "Flagged: " + (", ".join(flagged) if flagged else "none"), ""]
  return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  # sessions
  assert [session_of_hour(h) for h in (0, 6, 7, 11, 12, 15, 16, 19, 20, 23)] == ["asia", "asia", "london", "london", "overlap", "overlap", "ny", "ny", "late", "late"]
  # variance ratio: a random walk is ~1, a perfectly alternating series is far below 1, a persistent one far above 1
  rng = np.random.default_rng(1)
  walk = rng.normal(size=20000)
  assert abs(variance_ratio(walk, 4) - 1) < 0.1
  alt = np.tile([1.0, -1.0], 5000) + rng.normal(scale=0.05, size=10000)
  assert variance_ratio(alt, 2) < 0.2
  persistent = np.repeat(rng.normal(size=5000), 4)
  assert variance_ratio(persistent, 4) > 2.5
  # commission: $3 per lot per side
  deals = {"deals": [{"symbol_id": 1, "filled_volume": 10_000_000, "commission": -300, "money_digits": 2, "price": 1.1}, {"symbol_id": 1, "filled_volume": 10_000_000, "commission": -300,
                                                                                                                            "money_digits": 2, "price": 1.1, "close": {}},
                     {"symbol_id": 4, "filled_volume": 10_000_000, "commission": -300, "money_digits": 2, "price": 158.0},
                     {"symbol_id": 4, "filled_volume": 10_000_000, "commission": -300, "money_digits": 2, "price": 158.0, "close": {}}]}
  c = costs(deals)
  assert abs(c["EURUSD"]["commission_usd_per_lot_round_trip"] - 6.0) < 1e-9 and abs(c["EURUSD"]["commission_pips"] - 0.6) < 1e-9
  assert abs(c["USDJPY"]["commission_pips"] - 6.0 / (1000 / 158.0)) < 1e-9
  # London breakout: day 1 breaks the Asia high and closes above it, day 2 breaks it and closes back inside
  rows = []
  for d, close in ((0, 1.10), (1, 1.00)):
    base = 1_800_000_000 - 1_800_000_000 % 86400 + d * 86400
    for h in range(24):
      high = 1.0 + (0.05 if h == 8 else 0.0) + 0.01
      rows.append([base + h * 3600, 1.0, high, 0.99, close if h == 11 else 1.0, 0])
  h1 = nc.Frame("EURUSD", "H1", rows)
  lb = london_breakout(h1)
  assert lb["days"] == 2 and lb["held"] == 1, lb
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("command", nargs="?", choices=["moves", "noise", "costs"])
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture", action="append", default=[], help="SYMBOL=path of the bar capture, repeatable")
  parser.add_argument("--deals")
  parser.add_argument("--events", help="the calendar: lines of ts_utc|currency (high-impact, timed) read from the events table")
  parser.add_argument("--stop-medians", help="JSON {pair: {frame: median structural stop pips}} for the A3 flag (from the setup study)")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  captures = {}
  for item in args.capture:
    symbol, path = item.split("=", 1)
    captures[symbol] = load_capture(path)
  medians = json.loads(Path(args.stop_medians).read_text()) if args.stop_medians else {}
  parts = []
  if args.command in ("moves", None):
    parts.append(a1(captures))
    parts.append(news_effect(captures, load_events(args.events) if args.events else []))
  if args.command in ("noise", None):
    parts.append(a2_noise(captures))
  if args.command in ("costs", None) and args.deals:
    parts.append(a3(par1_broker_raw(args.deals), medians))
  print("\n".join(parts))


def load_events(path: str) -> list[tuple[int, str]]:
  rows = [line.strip().split("|") for line in Path(path).read_text().splitlines()[1:] if "|" in line]
  return [(int(a), b) for a, b in rows if a.isdigit()]


def par1_broker_raw(path: str) -> dict:
  return json.loads(Path(path).read_text(encoding="utf-8"))


if __name__ == "__main__":
  main()
