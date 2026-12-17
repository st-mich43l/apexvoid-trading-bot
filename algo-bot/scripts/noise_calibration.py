#!/usr/bin/env python3
"""PR-MATH1 §1: measure the market's noise, so every strategy threshold can be a formula on it instead of a pip number. Read-only study.

Input is bars only: one capture per symbol (``ctrader-feed --export-bars``, the PAR1c capture format) and, optionally, a spread sample. The study reads files and writes
two files under ``--out``: ``noise_calibration.json`` (symbol -> timeframe -> key -> {k_atr, k_atr_simple, ci, n, method, ...}) and ``report.md``. It touches no strategy,
configuration, database, network or service.

ATR is the engine's own ATR(14) of the closed bars of the timeframe. The engine has two: ``WilderATR`` (the window the strategies that carry ``atr_length`` use) and
``SimpleATR`` (the canonical series ``analysis.indicators.atr`` selects and the zone strategies read). ``k_atr`` is in Wilder ATR, ``k_atr_simple`` in the simple one; a strategy
reads the one it divides by.

Every estimate is a distance in ATR units found on closed bars, with a 90% bootstrap interval (1,000 resamples). Fewer than ``MIN_N`` (100) events is "insufficient" and the
value falls back to the pooled one: all FX pairs of the same timeframe for an FX pair, all of M5/M15/H1 for XAU. The fallback is named in ``method``.

  1  spread                   median and p90 of the spread sample in pips and in ATR
  2  penetration that held    a confirmed fractal (n=2) swing level, later wicked through, closed back within 3 bars and not closed through for 12 bars:
                              the wick beyond the level in ATR; q50/q75/q90/q95. q90 is the stop buffer.
  3  real break               a close beyond the level that stays beyond it for 12 bars against one that is closed back: the close distance that separates them is the
                              Youden J maximum; the ROC AUC says how well any distance separates them at all
  4  sweep that reversed      the wick beyond the level with a close back inside within 3 bars; success = 1R before 1R against, the stop beyond the sweep extreme:
                              minimum_sweep = the Youden J depth, maximum_sweep = q95 of the reversing sweeps; minimum_reclaim the same on the reclaim depth
  5  retest touch tolerance   after a real break, the first return towards the level; q75 of how far short of the level the retests that worked turned
  6  level cluster tolerance  two consecutive swing levels are one barrier when the first excursion into them reaches the far level and turns there (within 0.25 ATR of it):
                              q75 of their distance
  7  FVG / iFVG gap           a three-bar gap; respected = price enters it and leaves 1x its width on the far side without a close through it:
                              minimum gap = the Youden J size, width cap = q90 of the respected gaps

  python noise_calibration.py --selftest
  python noise_calibration.py --capture XAU.json --capture EURUSD.json ... --spreads spreads.json --out /tmp/math1
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import hashlib
import json
import re
import sys
import zlib
from pathlib import Path

import numpy as np

MIN_N = 100
RESAMPLES = 1000
SEED = 20261217
ATR_LENGTH = 14
WARMUP = 40
FRACTAL_N = 2
RECLAIM_BARS = 3
HOLD_BARS = 12
SWEEP_HORIZON = 48
RETEST_HORIZON = 60
LEVEL_LIFE = 300
CLUSTER_TURN_ATR = 0.25  # how close to the far level an excursion must turn for the two levels to count as one barrier
TIMEFRAMES = ("M5", "M15", "H1")
PIP = {"XAU": 0.1, "EURUSD": 0.0001, "GBPUSD": 0.0001, "GBPJPY": 0.01, "USDJPY": 0.01}
FX = ("EURUSD", "GBPUSD", "GBPJPY", "USDJPY")
NO_BOOT = "-"


# ------------------------------------------------------------------ ATR: the engine's two series (analysis-engine/internal/indicator/atr.go)


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
  tr = h - l
  if len(h) > 1:
    tr[1:] = np.maximum(tr[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
  return tr


def simple_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, length: int = ATR_LENGTH) -> np.ndarray:
  """tr.rolling(length, min_periods=1).mean()"""
  tr = true_range(h, l, c)
  csum = np.cumsum(tr)
  out = np.empty(len(tr))
  for i in range(len(tr)):
    start = max(0, i - length + 1)
    out[i] = (csum[i] - (csum[start - 1] if start else 0.0)) / (i - start + 1)
  return out


def wilder_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, length: int = ATR_LENGTH) -> np.ndarray:
  """seed = mean of the first `length` true ranges, then atr += (tr - atr) / length; NaN before the seed."""
  tr = true_range(h, l, c)
  out = np.full(len(tr), np.nan)
  if len(tr) <= length:
    return out
  prev = float(np.mean(tr[:length]))
  out[length - 1] = prev
  for i in range(length, len(tr)):
    prev += (tr[i] - prev) / length
    out[i] = prev
  return out


class Frame:
  """One symbol on one timeframe: closed bars and the two ATR series."""

  def __init__(self, symbol: str, timeframe: str, rows: list[list[float]]):
    arr = np.array(rows, dtype=float)
    self.symbol, self.timeframe = symbol, timeframe
    self.t, self.o, self.h, self.l, self.c = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4]
    self.pip = PIP[symbol]
    self.wilder = wilder_atr(self.h, self.l, self.c)
    self.simple = simple_atr(self.h, self.l, self.c)
    self.n = len(self.c)

  def ok(self, i: int) -> bool:
    return i >= WARMUP and np.isfinite(self.wilder[i]) and self.wilder[i] > 0 and self.simple[i] > 0


# ------------------------------------------------------------------ events: price distances with the ATR at the decision bar


class Events:
  """A list of (distance in price, Wilder ATR, simple ATR, label) rows. Label is 1/0 or -1 when the event has none."""

  def __init__(self) -> None:
    self.rows: list[tuple[float, float, float, int]] = []

  def add(self, frame: Frame, bar: int, distance: float, label: int = -1) -> None:
    self.rows.append((float(distance), float(frame.wilder[bar]), float(frame.simple[bar]), label))

  def arrays(self, variant: str) -> tuple[np.ndarray, np.ndarray]:
    if not self.rows:
      return np.empty(0), np.empty(0, dtype=int)
    arr = np.array(self.rows, dtype=float)
    atr = arr[:, 1] if variant == "wilder" else arr[:, 2]
    return arr[:, 0] / atr, arr[:, 3].astype(int)

  def extend(self, other: "Events") -> None:
    self.rows.extend(other.rows)

  def __len__(self) -> int:
    return len(self.rows)


def swings(f: Frame) -> list[tuple[int, int, float]]:
  """(kind, bar, price) of every confirmed fractal swing, n=2 each side, kind +1 high / -1 low, ordered by bar. Known from bar+n."""
  out: list[tuple[int, int, float]] = []
  n = FRACTAL_N
  for i in range(n, f.n - n):
    left, right = slice(i - n, i), slice(i + 1, i + 1 + n)
    if f.h[i] > f.h[left].max() and f.h[i] > f.h[right].max():
      out.append((1, i, float(f.h[i])))
    if f.l[i] < f.l[left].min() and f.l[i] < f.l[right].min():
      out.append((-1, i, float(f.l[i])))
  out.sort(key=lambda s: s[1])
  return out


def beyond(f: Frame, kind: int, bar: int, level: float) -> tuple[float, float]:
  """(extreme excursion beyond the level, close excursion beyond it) of a bar; positive = beyond, in price. A high is breached upwards, a low downwards."""
  if kind > 0:
    return f.h[bar] - level, f.c[bar] - level
  return level - f.l[bar], level - f.c[bar]


def level_events(f: Frame) -> dict[str, Events]:
  """Walk every swing level from its confirmation until it dies (the first close through it that stays) or LEVEL_LIFE bars pass."""
  out = {k: Events() for k in ("held", "break", "sweep_depth", "sweep_reclaim", "retest_miss", "level_cluster")}
  levels = swings(f)
  for kind, i, level in levels:
    start = i + FRACTAL_N + 1
    j = start
    swept = False  # a level yields one held-penetration and one sweep event: its first wick through, so the events are not the same excursion counted again
    end = min(f.n - HOLD_BARS - SWEEP_HORIZON - 2, i + LEVEL_LIFE)
    while j < end:
      wick, close = beyond(f, kind, j, level)
      if wick <= 0:
        j += 1
        continue
      if not f.ok(j - 1):
        break
      decision = j - 1
      # a close back inside within RECLAIM_BARS bars (the bar j itself counts)
      back = next((k for k in range(j, j + RECLAIM_BARS) if beyond(f, kind, k, level)[1] <= 0), None)
      if back is not None:
        peak = max(beyond(f, kind, k, level)[0] for k in range(j, back + 1))
        stayed_in = all(beyond(f, kind, k, level)[1] <= 0 for k in range(back + 1, back + 1 + HOLD_BARS))
        if swept:
          j = back + 1
          continue
        swept = True
        if stayed_in:
          out["held"].add(f, decision, peak)
        # a sweep: success is 1R before 1R against, stop beyond the extreme, entry at the reclaim close
        risk = (f.h[j : back + 1].max() - f.c[back]) if kind > 0 else (f.c[back] - f.l[j : back + 1].min())
        if risk > 0:
          label = reaches_r(f, kind, back, risk)
          out["sweep_depth"].add(f, decision, peak, label)
          out["sweep_reclaim"].add(f, decision, (level - f.c[back]) if kind > 0 else (f.c[back] - level), label)
        j = back + 1
        continue
      # a close beyond the level that stays beyond it HOLD_BARS bars is a real break; one that is reclaimed is a false break
      stays = all(beyond(f, kind, k, level)[1] > 0 for k in range(j + 1, j + 1 + HOLD_BARS))
      out["break"].add(f, decision, close, 1 if stays else 0)
      if stays:
        retest(f, kind, j, level, out["retest_miss"])
        break
      # one false break is one event: carry on from the close back inside, not from the next bar of the same excursion
      j = next((k for k in range(j + 1, min(f.n, j + 1 + HOLD_BARS)) if beyond(f, kind, k, level)[1] <= 0), j) + 1
  cluster(f, levels, out["level_cluster"])
  return out


def reaches_r(f: Frame, kind: int, entry_bar: int, risk: float) -> int:
  """The sweep trade: entry at the reclaim close, short after a high sweep. 1R before the stop (a bar that reaches both counts against)."""
  entry = f.c[entry_bar]
  for k in range(entry_bar + 1, min(f.n, entry_bar + 1 + SWEEP_HORIZON)):
    if kind > 0:
      if f.h[k] >= entry + risk:
        return 0
      if f.l[k] <= entry - risk:
        return 1
    else:
      if f.l[k] <= entry - risk:
        return 0
      if f.h[k] >= entry + risk:
        return 1
  return 0


def retest(f: Frame, kind: int, broke: int, level: float, sink: Events) -> None:
  """After a real break of a level, the first return towards it. The miss is how far short of the level the pullback turned (0 = it reached it).
  The retest worked when no close went back through the level and price then got 1 ATR clear of it within HOLD_BARS bars."""
  decision = broke + HOLD_BARS
  if not f.ok(decision):
    return
  atr = f.wilder[decision]
  # sign convention: dist > 0 is the side the break went to
  sign = 1.0 if kind > 0 else -1.0
  k = broke + HOLD_BARS + 1
  stop = min(f.n - HOLD_BARS - 2, broke + HOLD_BARS + RETEST_HORIZON)
  while k < stop and sign * ((f.l[k] if kind > 0 else f.h[k]) - level) > 1.0 * atr:
    k += 1  # still further than one ATR from the level
  if k >= stop:
    return
  # the pullback: from the first bar within an ATR until a close back clear of the level by an ATR, or a close through the level
  turn = sign * ((f.l[k] if kind > 0 else f.h[k]) - level)
  m = k
  worked = 0
  end = min(f.n, k + HOLD_BARS + 1)
  while m < end:
    gap = sign * ((f.l[m] if kind > 0 else f.h[m]) - level)
    turn = min(turn, gap)
    if sign * (f.c[m] - level) <= 0:
      break
    if sign * (f.c[m] - level) >= 1.0 * f.wilder[min(m, f.n - 1)] and m > k:
      worked = 1
      break
    m += 1
  if worked:
    sink.add(f, decision, max(0.0, turn), 1)
  else:
    sink.add(f, decision, max(0.0, turn), 0)


def cluster(f: Frame, levels: list[tuple[int, int, float]], sink: Events) -> None:
  """Two consecutive same-side swing levels within a window are one barrier when the first excursion into them turns between them (inside their span)."""
  for kind in (1, -1):
    same = [s for s in levels if s[0] == kind]
    for a, b in zip(same, same[1:]):
      (_, ia, la), (_, ib, lb) = a, b
      if ib - ia > 120 or not f.ok(ib + FRACTAL_N):
        continue
      near, far = (min(la, lb), max(la, lb)) if kind > 0 else (max(la, lb), min(la, lb))
      reach = None
      for j in range(ib + FRACTAL_N + 1, min(f.n, ib + FRACTAL_N + 1 + LEVEL_LIFE)):
        wick, _ = beyond(f, kind, j, near)
        if wick > 0:
          # the excursion runs until the first close back on the near side of the nearer level
          peak = wick
          for k in range(j, min(f.n, j + LEVEL_LIFE)):
            peak = max(peak, beyond(f, kind, k, near)[0])
            if beyond(f, kind, k, near)[1] <= 0 and k > j:
              break
          reach = peak
          break
      if reach is None:
        continue
      span = abs(lb - la)
      # one barrier: the excursion reaches the far level and turns there (within CLUSTER_TURN_ATR of it). Turning between the two means the near one was a barrier by
      # itself, running past the far one means neither held. A wider span is not easier to satisfy (it asks the excursion to travel further), so the span's quantile is no
      # artefact of the definition.
      turn = CLUSTER_TURN_ATR * f.wilder[ib + FRACTAL_N]
      sink.add(f, ib + FRACTAL_N, span, 1 if span <= reach <= span + turn else 0)


def gap_events(f: Frame) -> tuple[Events, Events]:
  """Three-bar gaps (bar i-1 and bar i+1 do not overlap). Respected: price re-enters the gap and gets 1 gap width clear on the far side
  within HOLD_BARS bars with no close through the gap's far edge. Returns (every gap with its label, only the retested ones)."""
  allg, tested = Events(), Events()
  for i in range(1, f.n - 1 - RETEST_HORIZON):
    for kind in (1, -1):
      if kind > 0:
        lo, hi = f.h[i - 1], f.l[i + 1]
      else:
        lo, hi = f.h[i + 1], f.l[i - 1]
      width = hi - lo
      if width <= 0 or not f.ok(i + 1):
        continue
      bound = i + 2 + RETEST_HORIZON
      entered = None
      for k in range(i + 2, bound):
        if (kind > 0 and f.l[k] <= hi) or (kind < 0 and f.h[k] >= lo):
          entered = k
          break
        # the gap is gone: filled through without being entered above, or closed through
        if (kind > 0 and f.c[k] < lo) or (kind < 0 and f.c[k] > hi):
          break
      if entered is None:
        allg.add(f, i + 1, width, -1)
        continue
      label = 0
      for k in range(entered, min(f.n, entered + HOLD_BARS + 1)):
        if (kind > 0 and f.c[k] < lo) or (kind < 0 and f.c[k] > hi):
          break
        if (kind > 0 and f.h[k] >= hi + width) or (kind < 0 and f.l[k] <= lo - width):
          label = 1
          break
      allg.add(f, i + 1, width, label)
      tested.add(f, i + 1, width, label)
  return allg, tested


# ------------------------------------------------------------------ statistics


def youden(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
  """(threshold, J) maximising TPR - FPR of "x >= threshold predicts y == 1". (nan, 0) when one class is empty."""
  pos, neg = int((y == 1).sum()), int((y == 0).sum())
  if pos == 0 or neg == 0:
    return float("nan"), 0.0
  order = np.argsort(x, kind="stable")
  xs, ys = x[order], y[order]
  # predicting 1 for every x >= xs[k]: positives at or above k
  pos_above = pos - np.concatenate(([0], np.cumsum(ys == 1)[:-1]))
  neg_above = neg - np.concatenate(([0], np.cumsum(ys == 0)[:-1]))
  j = pos_above / pos - neg_above / neg
  # only the first index of a tied value is a distinct threshold
  first = np.concatenate(([True], xs[1:] != xs[:-1]))
  j = np.where(first, j, -np.inf)
  k = int(np.argmax(j))
  return float(xs[k]), float(j[k])


def auc(x: np.ndarray, y: np.ndarray) -> float:
  pos, neg = int((y == 1).sum()), int((y == 0).sum())
  if pos == 0 or neg == 0:
    return float("nan")
  ranks = np.empty(len(x))
  order = np.argsort(x, kind="stable")
  xs = x[order]
  i = 0
  while i < len(xs):
    k = i
    while k + 1 < len(xs) and xs[k + 1] == xs[i]:
      k += 1
    ranks[order[i : k + 1]] = (i + k) / 2.0 + 1.0
    i = k + 1
  return float((ranks[y == 1].sum() - pos * (pos + 1) / 2.0) / (pos * neg))


def quantile(q: float):
  return lambda x, y: float(np.quantile(x, q))


def bootstrap(stat, x: np.ndarray, y: np.ndarray, rng: np.random.Generator) -> tuple[float, float]:
  n = len(x)
  if n < 2:
    return float("nan"), float("nan")
  values = []
  for _ in range(RESAMPLES):
    idx = rng.integers(0, n, n)
    v = stat(x[idx], y[idx])
    if np.isfinite(v):
      values.append(v)
  if not values:
    return float("nan"), float("nan")
  return float(np.quantile(values, 0.05)), float(np.quantile(values, 0.95))


def stat_youden(x: np.ndarray, y: np.ndarray) -> float:
  return youden(x, y)[0]


# Estimators: key -> (event source, label filter, statistic, label)
def rows_of(events: Events, variant: str, labelled: bool | None = None, label: int | None = None) -> tuple[np.ndarray, np.ndarray]:
  x, y = events.arrays(variant)
  keep = np.isfinite(x)
  if labelled is True:
    keep &= y >= 0
  if label is not None:
    keep &= y == label
  return x[keep], y[keep]


ESTIMATES = {
  # key                     source        selection of rows                      statistic                         what the Go key becomes
  "stop_buffer_q50": ("held", dict(), quantile(0.50)),
  "stop_buffer_q75": ("held", dict(), quantile(0.75)),
  "stop_buffer_q90": ("held", dict(), quantile(0.90)),
  "stop_buffer_q95": ("held", dict(), quantile(0.95)),
  "break_close": ("break", dict(labelled=True), stat_youden),
  "minimum_sweep": ("sweep_depth", dict(labelled=True), stat_youden),
  "maximum_sweep": ("sweep_depth", dict(label=1), quantile(0.95)),
  "minimum_reclaim": ("sweep_reclaim", dict(labelled=True), stat_youden),
  "retest_touch": ("retest_miss", dict(label=1), quantile(0.75)),
  "level_cluster": ("level_cluster", dict(label=1), quantile(0.75)),
  "fvg_minimum_gap": ("gap_tested", dict(labelled=True), stat_youden),
  "fvg_width_cap": ("gap_tested", dict(label=1), quantile(0.90)),
}
SEPARATING = ("break_close", "minimum_sweep", "minimum_reclaim", "fvg_minimum_gap")


def stream(seed: int, *name: str) -> np.random.Generator:
  """One bootstrap stream per estimate, so an estimate does not depend on which others were computed before it."""
  return np.random.default_rng([seed, zlib.crc32(":".join(name).encode())])


def estimate(events: dict[str, Events], key: str, variant: str, rng: np.random.Generator | None):
  source, selection, stat = ESTIMATES[key]
  x, y = rows_of(events[source], variant, **selection)
  n = len(x)
  if n == 0:
    return {"value": float("nan"), "n": 0, "ci": (float("nan"), float("nan"))}
  value = stat(x, y)
  ci = bootstrap(stat, x, y, rng) if rng is not None else (float("nan"), float("nan"))
  out = {"value": value, "n": n, "ci": ci}
  if key in SEPARATING and len(np.unique(y)) > 1:
    out["auc"] = auc(x, y)
  return out


def merged(parts: list[dict[str, Events]]) -> dict[str, Events]:
  out: dict[str, Events] = {}
  for part in parts:
    for name, events in part.items():
      out.setdefault(name, Events()).extend(events)
  return out


# ------------------------------------------------------------------ the study


def load_capture(path: Path) -> tuple[str, dict[str, list[list[float]]]]:
  data = json.loads(path.read_text(encoding="utf-8"))
  assert data["columns"][:5] == ["t", "open", "high", "low", "close"], data["columns"]
  return data["symbol"], data["timeframes"]


def study(captures: dict[str, dict[str, list[list[float]]]], spreads: dict[str, list[float]], seed: int = SEED) -> dict:
  frames: dict[tuple[str, str], Frame] = {}
  events: dict[tuple[str, str], dict[str, Events]] = {}
  for symbol, tfs in captures.items():
    for tf in TIMEFRAMES:
      if tf not in tfs or len(tfs[tf]) < WARMUP + 2 * HOLD_BARS:
        continue
      f = Frame(symbol, tf, tfs[tf])
      frames[(symbol, tf)] = f
      ev = level_events(f)
      allg, tested = gap_events(f)
      ev["gap_all"], ev["gap_tested"] = allg, tested
      events[(symbol, tf)] = ev
  pools: dict[tuple[str, str], dict[str, Events]] = {}
  for symbol, tf in events:
    if symbol == "XAU":
      peers = [events[(symbol, t)] for t in TIMEFRAMES if (symbol, t) in events]
      scope = "XAU M5+M15+H1"
    else:
      peers = [events[(s, tf)] for s in FX if (s, tf) in events]
      scope = f"FX pairs {tf}"
    pools[(symbol, tf)] = (merged(peers), scope)  # type: ignore[assignment]
  result: dict = {"meta": {"min_n": MIN_N, "resamples": RESAMPLES, "seed": seed, "atr_length": ATR_LENGTH, "fractal_n": FRACTAL_N, "reclaim_bars": RECLAIM_BARS,
                           "hold_bars": HOLD_BARS, "sweep_horizon": SWEEP_HORIZON, "retest_horizon": RETEST_HORIZON}, "symbols": {}, "terciles": {}, "atr_ratio": {}}
  for (symbol, tf), ev in sorted(events.items()):
    f = frames[(symbol, tf)]
    pooled, scope = pools[(symbol, tf)]
    node = result["symbols"].setdefault(symbol, {}).setdefault(tf, {})
    ready = f.wilder[np.isfinite(f.wilder)]
    node["bars"] = {"n": int(f.n), "first": int(f.t[0]), "last": int(f.t[-1]), "atr_median_pips": float(np.median(ready) / f.pip),
                    "atr_p10_pips": float(np.quantile(ready, 0.1) / f.pip), "atr_p90_pips": float(np.quantile(ready, 0.9) / f.pip)}
    result["atr_ratio"].setdefault(symbol, {})[tf] = float(np.median(f.simple[WARMUP:][np.isfinite(f.wilder[WARMUP:])] / f.wilder[WARMUP:][np.isfinite(f.wilder[WARMUP:])]))
    for key in ESTIMATES:
      own = {v: estimate(ev, key, v, stream(seed, symbol, tf, key) if v == "wilder" else None) for v in ("wilder", "simple")}
      method = "own"
      fallback = None
      if own["wilder"]["n"] < MIN_N:
        pool = {v: estimate(pooled, key, v, stream(seed, symbol, tf, key, "pool") if v == "wilder" else None) for v in ("wilder", "simple")}
        if pool["wilder"]["n"] >= MIN_N:
          method, fallback, own = f"pooled ({scope})", scope, pool
        else:
          method = "insufficient"
      entry = {"k_atr": own["wilder"]["value"], "k_atr_simple": own["simple"]["value"], "ci": list(own["wilder"]["ci"]), "n": own["wilder"]["n"], "method": method}
      if method != "own" and fallback is None:
        entry["own_n"] = own["wilder"]["n"]
      if fallback:
        entry["own_n"] = estimate(ev, key, "wilder", None)["n"]
        entry["fallback"] = fallback
      if "auc" in own["wilder"]:
        entry["auc"] = own["wilder"]["auc"]
      node[key] = entry
    node["terciles"] = terciles(f, ev)
    node["spread"] = spread_entry(symbol, f, spreads.get(symbol, []))
  # The configuration default is the pooled value, ATR-normalised so the symbols are comparable: all symbols on one timeframe, and all symbols on every timeframe ("ALL", for
  # a strategy that reads several). A symbol overrides it only where its own interval excludes the pooled value.
  result["pooled"] = {}
  groups = {tf: [ev for (s, t), ev in events.items() if t == tf] for tf in TIMEFRAMES}
  groups["ALL"] = [ev for ev in events.values()]
  for name, parts in groups.items():
    if not parts:
      continue
    pooled = merged(parts)
    result["pooled"][name] = {}
    for key in ESTIMATES:
      w, sm = estimate(pooled, key, "wilder", stream(seed, "pooled", name, key)), estimate(pooled, key, "simple", None)
      entry = {"k_atr": w["value"], "k_atr_simple": sm["value"], "ci": list(w["ci"]), "n": w["n"], "method": f"pooled over {len(parts)} symbol-timeframes"}
      if "auc" in w:
        entry["auc"] = w["auc"]
      result["pooled"][name][key] = entry
  for symbol, tfs in result["symbols"].items():
    for tf, node in tfs.items():
      for key in ESTIMATES:
        ref = result["pooled"].get(tf, {}).get(key)
        e = node[key]
        e["differs_from_pooled"] = bool(ref and np.isfinite(e["k_atr"]) and np.isfinite(e["ci"][0]) and not (e["ci"][0] <= ref["k_atr"] <= e["ci"][1]))
  result["captures"] = {s: {tf: len(rows) for tf, rows in tfs.items()} for s, tfs in captures.items()}
  return result


def terciles(f: Frame, ev: dict[str, Events]) -> dict:
  """The deferred question: does the held-penetration q90 (in ATR) move with the ATR level? Bars split in three by ATR rank within this frame."""
  rows = np.array(ev["held"].rows, dtype=float) if len(ev["held"]) else np.empty((0, 4))
  if len(rows) < 3 * 20:
    return {"n": int(len(rows)), "note": "insufficient"}
  atr = rows[:, 1]
  lo, hi = np.quantile(atr, [1 / 3, 2 / 3])
  out = {}
  for name, mask in (("low", atr <= lo), ("mid", (atr > lo) & (atr <= hi)), ("high", atr > hi)):
    x = rows[mask, 0] / rows[mask, 1]
    out[name] = {"n": int(mask.sum()), "q90_atr": float(np.quantile(x, 0.9)) if mask.sum() else float("nan"), "atr_pips": float(np.median(rows[mask, 1]) / f.pip)}
  return out


def spread_entry(symbol: str, f: Frame, sample: list[float]) -> dict:
  if not sample:
    return {"n": 0, "note": "no spread sample"}
  s = np.array(sample, dtype=float)
  atr_pips = float(np.median(f.wilder[np.isfinite(f.wilder)]) / f.pip)
  return {"n": int(len(s)), "median_pips": float(np.median(s)), "p90_pips": float(np.quantile(s, 0.9)), "median_atr": float(np.median(s) / atr_pips),
          "p90_atr": float(np.quantile(s, 0.9) / atr_pips), "atr_median_pips": atr_pips}


# ------------------------------------------------------------------ report


def fmt(v: float, digits: int = 3) -> str:
  return "n/a" if v is None or not np.isfinite(v) else f"{v:.{digits}f}"


def table(header: list[str], rows: list[list[str]]) -> str:
  lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
  lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
  return "\n".join(lines)


def report(result: dict, captures_meta: dict) -> str:
  out = ["# PR-MATH1 noise calibration", "",
         f"Study of closed bars. ATR is the engine's ATR({ATR_LENGTH}) of the same timeframe: `k_atr` is in Wilder ATR (the window strategies with `atr_length`), `k_atr_simple` in the simple ATR "
         f"(the canonical series the zone strategies read). Bootstrap: {RESAMPLES} resamples, 90% interval, seed {result['meta']['seed']}. n < {MIN_N} is insufficient and falls back to the pooled value (named).", ""]
  out += ["## Input", "", table(["symbol", "timeframe", "bars", "first (UTC)", "last (UTC)", "ATR median pips", "ATR p10-p90 pips", "simple/Wilder ATR"],
          [[s, tf, d["bars"]["n"], dt.datetime.fromtimestamp(d["bars"]["first"], dt.timezone.utc).strftime("%Y-%m-%d"),
            dt.datetime.fromtimestamp(d["bars"]["last"], dt.timezone.utc).strftime("%Y-%m-%d"), fmt(d["bars"]["atr_median_pips"], 1),
            f"{fmt(d['bars']['atr_p10_pips'], 1)}-{fmt(d['bars']['atr_p90_pips'], 1)}", fmt(result["atr_ratio"][s][tf], 3)]
           for s in result["symbols"] for tf, d in result["symbols"][s].items()]), ""]
  out += ["## 1. Spread (sample of the spread at plan admission, demo account)", "",
          table(["symbol", "n", "median pips", "p90 pips", "median / ATR(M5)", "p90 / ATR(M5)"],
                [[s, sp["n"], fmt(sp.get("median_pips"), 2), fmt(sp.get("p90_pips"), 2), fmt(sp.get("median_atr"), 4), fmt(sp.get("p90_atr"), 4)]
                 for s, tfs in result["symbols"].items() for sp in [tfs.get("M5", {}).get("spread", {"n": 0})]]), ""]
  sections = [("2. Penetration that held (stop buffer = q90)", ["stop_buffer_q50", "stop_buffer_q75", "stop_buffer_q90", "stop_buffer_q95"]),
              ("3. Real break (close beyond the level, Youden J)", ["break_close"]),
              ("4. Sweep that reversed", ["minimum_sweep", "maximum_sweep", "minimum_reclaim"]),
              ("5. Retest touch tolerance (q75 miss of the retests that worked)", ["retest_touch"]),
              ("6. Level cluster tolerance (q75)", ["level_cluster"]),
              ("7. FVG / iFVG gap", ["fvg_minimum_gap", "fvg_width_cap"])]
  for title, keys in sections:
    rows = []
    for s, tfs in result["symbols"].items():
      for tf, d in tfs.items():
        for key in keys:
          e = d[key]
          rows.append([s, tf, key, fmt(e["k_atr"]), f"{fmt(e['ci'][0])} - {fmt(e['ci'][1])}", e["n"], fmt(e.get("auc"), 3) if "auc" in e else "", fmt(e["k_atr_simple"]), e["method"]])
    out += [f"## {title}", "", table(["symbol", "tf", "key", "k (Wilder ATR)", "90% interval", "n", "AUC", "k (simple ATR)", "method"], rows), ""]
  prow = [[name, key, fmt(e["k_atr"]), f"{fmt(e['ci'][0])} - {fmt(e['ci'][1])}", e["n"], fmt(e.get("auc"), 3) if "auc" in e else "", fmt(e["k_atr_simple"]),
           ", ".join(f"{s} {tf}" for s, tfs in result["symbols"].items() for tf, d in tfs.items() if name == tf and d[key].get("differs_from_pooled"))]
          for name, keys in result["pooled"].items() for key, e in keys.items()]
  out += ["## Pooled values (the configuration default) and the symbols whose own interval excludes them", "",
          table(["pool", "key", "k (Wilder ATR)", "90% interval", "n", "AUC", "k (simple ATR)", "symbol timeframes that differ (own interval excludes the pooled k)"], prow), ""]
  rows = []
  for s, tfs in result["symbols"].items():
    for tf, d in tfs.items():
      t = d["terciles"]
      if "low" in t:
        rows.append([s, tf] + [f"{fmt(t[k]['q90_atr'])} (n={t[k]['n']}, ATR {fmt(t[k]['atr_pips'], 1)} pips)" for k in ("low", "mid", "high")])
  out += ["## Deferred check: held-penetration q90 by ATR tercile", "", "If q90 in ATR rises or falls across the terciles, a volatility regime term would be worth its own PR; if it is flat, ATR already carries the scale.", "",
          table(["symbol", "tf", "low ATR", "mid ATR", "high ATR"], rows), ""]
  return "\n".join(out)


# ------------------------------------------------------------------ selftest


def synthetic(seed: int, n: int = 6000, drift: float = 0.0, vol: float = 1.0) -> list[list[float]]:
  """A random walk with noise whose bars are known: used only to see the code run and the numbers sit where theory puts them."""
  rng = np.random.default_rng(seed)
  close = 1000 + np.cumsum(rng.normal(drift, vol, n))
  rows = []
  prev = 1000.0
  for i in range(n):
    o = prev
    c = close[i]
    h = max(o, c) + abs(rng.normal(0, vol * 0.4))
    low = min(o, c) - abs(rng.normal(0, vol * 0.4))
    rows.append([1_700_000_000 + i * 300, o, h, low, c, 100])
    prev = c
  return rows


def selftest() -> None:
  # ATR: the engine's two series on a hand-made frame
  h, l, c = np.array([2.0, 3.0, 4.0, 5.0]), np.array([1.0, 1.0, 2.0, 3.0]), np.array([1.5, 2.5, 3.5, 4.5])
  assert list(true_range(h, l, c)) == [1.0, 2.0, 2.0, 2.0]
  assert list(simple_atr(h, l, c, 2)) == [1.0, 1.5, 2.0, 2.0]
  w = wilder_atr(h, l, c, 2)
  assert np.isnan(w[0]) and w[1] == 1.5 and w[2] == 1.75 and abs(w[3] - 1.875) < 1e-12
  # Youden and AUC: a clean split at 5 and a coin flip
  x = np.arange(10.0)
  y = (x >= 5).astype(int)
  assert youden(x, y) == (5.0, 1.0) and auc(x, y) == 1.0
  rng = np.random.default_rng(1)
  assert abs(auc(rng.random(4000), rng.integers(0, 2, 4000)) - 0.5) < 0.05
  assert auc(np.array([1.0, 1.0, 1.0, 1.0]), np.array([0, 1, 0, 1])) == 0.5, "ties are half"
  assert np.isnan(youden(x, np.ones(10, dtype=int))[0])
  # a swing: bar 2 is a fractal high, bar 5 a fractal low
  f = Frame("XAU", "M5", [[i, 10, hh, ll, 10, 1] for i, (hh, ll) in enumerate([(11, 9), (11, 9), (14, 9), (11, 9), (11, 9), (11, 5), (11, 9), (11, 9)])])
  assert [(k, b) for k, b, _ in swings(f)] == [(1, 2), (-1, 5)]
  # a swing high at 100, a wick to 101 closed back inside next bar, then quiet: one held penetration of exactly 1.0 and one sweep
  rows = [[i, 90, 91 + (i % 2) * 0.5, 89, 90, 1] for i in range(WARMUP + 6)]
  base = len(rows)
  top = [[base + k, 90, 100 if k == 2 else 91, 89, 90, 1] for k in range(5)]
  tail = [[base + 5, 90, 101, 89, 100.5, 1], [base + 6, 100.5, 100.8, 98, 99, 1]] + [[base + 7 + k, 99, 99.5, 97, 98, 1] for k in range(HOLD_BARS + SWEEP_HORIZON + 6)]
  g = Frame("XAU", "M5", rows + top + tail)
  ev = level_events(g)
  assert len(ev["held"]) == 1 and abs(ev["held"].rows[0][0] - 1.0) < 1e-9, ev["held"].rows
  assert len(ev["sweep_depth"]) == 1
  # synthetic walks: events exist, quantiles are ordered, the intervals bracket the point, the fallback names its pool, and the same seed is the same answer
  caps = {"XAU": {tf: synthetic(i) for i, tf in enumerate(TIMEFRAMES)}, "EURUSD": {tf: synthetic(10 + i) for i, tf in enumerate(TIMEFRAMES)},
          "GBPUSD": {tf: synthetic(20 + i, n=300) for i, tf in enumerate(TIMEFRAMES)}}
  for sym in caps:
    for tf in TIMEFRAMES:
      for r in caps[sym][tf]:
        scale = PIP[sym] / 0.1
        r[1:5] = [v * scale for v in r[1:5]]
  result = study(caps, {"XAU": [0.5, 1.0, 1.5] * 40, "EURUSD": [0.1, 0.2] * 60})
  node = result["symbols"]["XAU"]["M5"]
  q = [node[f"stop_buffer_q{p}"]["k_atr"] for p in (50, 75, 90, 95)]
  assert node["stop_buffer_q50"]["n"] >= MIN_N and q == sorted(q) and q[0] > 0, q
  lo, hi = node["stop_buffer_q90"]["ci"]
  assert lo <= node["stop_buffer_q90"]["k_atr"] <= hi
  assert 0.5 <= node["break_close"].get("auc", 0.5) <= 1.0, "a close further beyond the level is no less likely to stay beyond it"
  short = result["symbols"]["GBPUSD"]["M5"]["stop_buffer_q90"]
  assert short["method"].startswith(("pooled (FX pairs M5", "insufficient")), short
  assert result["symbols"]["XAU"]["M5"]["spread"]["median_pips"] == 1.0
  again = study(caps, {"XAU": [0.5, 1.0, 1.5] * 40, "EURUSD": [0.1, 0.2] * 60})
  assert json.dumps(result, sort_keys=True) == json.dumps(again, sort_keys=True)
  text = report(result, {})
  assert "stop_buffer_q90" in text and "Deferred check" in text
  # the source is the guard: files in, files out
  src = Path(__file__).read_text(encoding="utf-8")
  tree = ast.parse(src)
  imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
    (n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
  for forbidden in ("redis", "socket", "urllib", "requests", "asyncpg", "psycopg", "sqlalchemy", "subprocess", "aiokafka", "http"):
    assert forbidden not in imported, f"read-only study imports {forbidden}"
  head = src.split("def selftest")[0]
  assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE \w+ SET|CREATE TABLE|DROP TABLE|TRUNCATE TABLE)\b", head)
  assert len(re.findall(r"\.write_text\(|\.write_bytes\(", src[src.index("\ndef main("):])) == 2, "two outputs: the json and the report"
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture", action="append", default=[], type=Path, help="a bars capture (ctrader-feed --export-bars), one per symbol")
  parser.add_argument("--spreads", type=Path, help="JSON {symbol: [spread in pips, ...]}")
  parser.add_argument("--out", type=Path, default=Path("noise_calibration"))
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  assert args.capture, "give at least one --capture"
  captures: dict[str, dict] = {}
  digests = {}
  for path in args.capture:
    symbol, tfs = load_capture(path)
    assert symbol in PIP, f"unknown symbol {symbol}"
    captures[symbol] = tfs
    digests[symbol] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
  spreads = json.loads(args.spreads.read_text(encoding="utf-8")) if args.spreads else {}
  result = study(captures, spreads)
  result["meta"]["capture_sha256"] = digests
  args.out.mkdir(parents=True, exist_ok=True)
  (args.out / "noise_calibration.json").write_text(json.dumps(result, indent=1, sort_keys=True, default=float), encoding="utf-8")
  (args.out / "report.md").write_text(report(result, digests), encoding="utf-8")
  print(f"wrote {args.out / 'noise_calibration.json'} and {args.out / 'report.md'}")


if __name__ == "__main__":
  sys.exit(main())
