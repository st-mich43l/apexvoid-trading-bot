#!/usr/bin/env python3
"""PR-SEL1: which setups win? Setup-selection factors per strategy, discovered on one period and confirmed on another. Read-only: it reads files and writes only ``--out``.

Two sources, the same factor code on both:

  replay  every setup the Algo Bot planner would have published on master geometry from the Analysis Engine replay (``par1_go_plans.py`` rows), traded or not, labelled with the PAR1
          execution model (``par1_model.py``): R of the modelled fills. Valid for differences between groups of setups, not as an absolute result.
  live    the broker's settled trades (``par1_broker.py`` over the ``ctrader-feed --export-deals`` file) joined to the plan snapshots and creation envelopes (``--books``: the output of
          the same SELECTs ``fxr1_loss_attribution.read_books`` runs, or ``--db-url`` to run them), R = broker money over money at risk (``fxr1_loss_attribution.build_trade``).

Splits, fixed before any analysis: D(iscovery) = replay setups 1 Sep - 15 Nov; A = replay 16 Nov - capture end; B = live settled trades 29 Sep - capture end.
A factor value counts only if it holds in D, in A and in B (see ``verdict_of``). Every factor is computed from the creation envelope and bars that CLOSED at or before the setup's
as-of time (the confirmation bar's close); ``--selftest`` poisons later bars and checks nothing moves.

  python sel1_setup_selection.py --selftest
  python sel1_setup_selection.py --plans XAU='plans/g2-XAU-*.plans.jsonl' --plans EURUSD='plans/v0-EURUSD-*.plans.jsonl' ... --envelopes 'env/*.env.jsonl' \\
      --capture XAU=data/XAU.json ... --deals data/deals.json --books data/books.json --out /tmp/sel1
"""

from __future__ import annotations

import argparse
import bisect
import collections
import datetime as dt
import glob
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fxr1_loss_attribution as fxr1  # noqa: E402
import par1_broker  # noqa: E402
import par1_model as M  # noqa: E402

UTC = dt.timezone.utc
SEC = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
STANDARD = ["key_level", "confluence_zone", "supply", "demand", "order_block", "fvg", "ifvg", "crt", "flip_zone", "break_retest", "round_number", "asia_range", "shock_retest"]
GROUPS = {"zone": ("supply", "demand", "order_block", "fvg"), "level": ("key_level", "flip_zone", "round_number")}
GROUPS["other"] = tuple(s for s in STANDARD if s not in GROUPS["zone"] + GROUPS["level"])
GROUP_OF = {strategy: group for group, members in GROUPS.items() for strategy in members}
SYMBOLS = {"XAU": (0.01, 0.1, 0.4), "EURUSD": (0.00001, 0.0001, 0.0), "GBPUSD": (0.00001, 0.0001, 0.0), "USDJPY": (0.001, 0.01, 0.0), "GBPJPY": (0.001, 0.01, 0.009)}
HANDLE = {"XAU": 50.0, "EURUSD": 0.005, "GBPUSD": 0.005, "USDJPY": 0.5, "GBPJPY": 0.5}  # a "round" handle every 50 pips
ts = lambda year, month, day: int(dt.datetime(year, month, day, tzinfo=UTC).timestamp())
REPLAY_START, DISCOVERY_END, WINDOW_END = ts(2026, 9, 1), ts(2026, 11, 16), ts(2026, 12, 19)
LIVE_START = ts(2026, 9, 29)
SPLITS = {"D": (REPLAY_START, DISCOVERY_END), "A": (DISCOVERY_END, WINDOW_END), "B": (LIVE_START, WINDOW_END)}
MIN_DISCOVERY_SIDE, MIN_CONFIRM_SIDE, MIN_LIVE_SIDE = 30, 1, 15
DRAWS, DEPARTURE_BARS, SWEEP_LOOKBACK, SWEEP_WINDOW, RANK_WINDOW = 4000, 96, 48, 3, 480


def split_of(at: float, source: str) -> str | None:
  if source == "live":
    return "B" if SPLITS["B"][0] <= at < SPLITS["B"][1] else None
  return "D" if SPLITS["D"][0] <= at < SPLITS["D"][1] else "A" if SPLITS["A"][0] <= at < SPLITS["A"][1] else None


# ---------------------------------------------------------------------------------------------------------------------------------------- bars

class Frame:
  """One timeframe of one symbol: bars ``[t, o, h, l, c, v]`` (``t`` the open), and the Wilder ATR(14) after each bar, which uses that bar and earlier ones only."""

  def __init__(self, bars: list[list[float]], seconds: int):
    self.bars, self.seconds, self.opens = bars, seconds, [b[0] for b in bars]
    self.atr: list[float | None] = []
    value = None
    ranges: list[float] = []
    for i, b in enumerate(bars):
      tr = (b[2] - b[3]) if i == 0 else max(b[2] - b[3], abs(b[2] - bars[i - 1][4]), abs(b[3] - bars[i - 1][4]))
      ranges.append(tr)
      if i + 1 < 14:
        self.atr.append(None)
      elif i + 1 == 14:
        value = sum(ranges) / 14
        self.atr.append(value)
      else:
        value = (value * 13 + tr) / 14
        self.atr.append(value)

  def last(self, at: float) -> int:
    """Index of the last bar that has CLOSED at or before ``at`` (-1 when none)."""
    return bisect.bisect_right(self.opens, at - self.seconds) - 1

  def atr_at(self, at: float) -> float | None:
    i = self.last(at)
    return self.atr[i] if i >= 0 else None

  def closed_between(self, first_open: float, at: float) -> list[list[float]]:
    """Bars opened at or after ``first_open`` that have closed at or before ``at``."""
    lo, hi = bisect.bisect_left(self.opens, first_open), self.last(at) + 1
    return self.bars[lo:hi] if hi > lo else []


class Bars:
  def __init__(self, timeframes: dict[str, list[list[float]]]):
    self.frames = {name: Frame(timeframes[name], SEC[name]) for name in ("M5", "M15", "H1") if name in timeframes}
    self.raw = timeframes
    h1 = self.frames["H1"]
    self.h1_rank = []  # for each H1 bar, the share of the previous RANK_WINDOW ATR values at or below its own
    window: collections.deque = collections.deque(maxlen=RANK_WINDOW)
    for value in h1.atr:
      if value is None:
        self.h1_rank.append(None)
        continue
      self.h1_rank.append(sum(1 for x in window if x <= value) / len(window) if len(window) >= 48 else None)
      window.append(value)

  def regime(self, at: float) -> str | None:
    i = self.frames["H1"].last(at)
    rank = self.h1_rank[i] if i >= 0 else None
    return None if rank is None else "low" if rank < 1 / 3 else "mid" if rank < 2 / 3 else "high"


def h4_trend(h1: Frame, at: float, direction: str) -> str:
  """With / against / neutral from the swing structure of H4 bars built from CLOSED H1 bars (fractal 2: higher highs and higher lows = up). A Python reading of the H4 structure:
  the engine does not publish H4, and ``structure.ClassifyEvent`` is not reachable from the published envelope."""
  last = h1.last(at)
  if last < 0:
    return "neutral"
  buckets: dict[int, list[list[float]]] = collections.OrderedDict()
  for b in h1.bars[max(0, last - 600): last + 1]:
    buckets.setdefault(int(b[0] // 14400) * 14400, []).append(b)
  h4 = [(start, max(b[2] for b in items), min(b[3] for b in items)) for start, items in buckets.items() if start + 14400 <= at and len(items) == 4]
  highs, lows = [], []
  for i in range(2, len(h4) - 2):
    if h4[i][1] > max(h4[i - 2][1], h4[i - 1][1], h4[i + 1][1], h4[i + 2][1]):
      highs.append(h4[i][1])
    if h4[i][2] < min(h4[i - 2][2], h4[i - 1][2], h4[i + 1][2], h4[i + 2][2]):
      lows.append(h4[i][2])
  if len(highs) < 2 or len(lows) < 2:
    return "neutral"
  state = "up" if highs[-1] > highs[-2] and lows[-1] > lows[-2] else "down" if highs[-1] < highs[-2] and lows[-1] < lows[-2] else "neutral"
  return "neutral" if state == "neutral" else "with" if (state == "up") == (direction == "BUY") else "against"


# ------------------------------------------------------------------------------------------------------------------------------------ factors

def structure_frame(payload: dict) -> str:
  codes = [e if isinstance(e, str) else e.get("code", "") for e in payload.get("evidence") or ()]
  frame = (payload.get("structure_timeframe") or (payload.get("structure") or {}).get("timeframe")
           or next((c[9:] for c in codes if c.startswith("htf_zone_")), "") or payload.get("timeframe") or "M5")
  return str(frame).upper()


def as_of(payload: dict) -> int:
  """The close of the confirmation bar: every bar used must have closed at or before it."""
  return int(payload["created_at"]) + SEC.get(str(payload.get("timeframe") or "M5").upper(), 300)


def room_r(payload: dict) -> float | None:
  components = ((payload.get("quality") or {}).get("components")) or {}
  for key in ("effective_room_r", "room_r_effective", "room_reward_risk", "room_r"):
    if isinstance(components.get(key), (int, float)):
      return float(components[key])
  return None


def episodes(bars: list[list[float]], low: float, high: float) -> int:
  count, inside = 0, False
  for b in bars:
    touching = b[3] <= high and b[2] >= low
    count += touching and not inside
    inside = touching
  return count


def compute_factors(payload: dict, symbol: str, direction: str, bars: Bars, published: "Published", fill: float | None, events: list, own_id: str) -> dict:
  """Every factor as a string value (or None when it cannot be computed causally). Reads nothing opened at or after ``as_of(payload)``."""
  at = as_of(payload)
  context = payload.get("technical_context") or {}
  zone = payload.get("entry") or {}
  low, high = zone.get("low"), zone.get("high")
  frame_name = structure_frame(payload)
  frame = bars.frames.get(frame_name) or bars.frames["M5"]
  h1 = bars.frames["H1"]
  out: dict = {"frame": frame_name if frame_name in SEC else None}
  structure = payload.get("structure") or {}
  formed = structure.get("formed_at") or payload.get("formed_at")
  confirmation = context.get("confirmation") or {}
  touch = confirmation.get("touch_bar_time") or payload["created_at"]
  atr_f = frame.atr_at(at)
  raw: dict = {}
  if low is not None and high is not None and high > low:
    known = formed is not None and formed < touch
    # Touches: separate visits of the band by closed bars in the 48 hours before the touching bar (or since the zone formed, when that is later); the run of bars that
    # leads into the touch is the approach, not a prior visit.
    start = max(formed + frame.seconds if known else 0, touch - 172800)
    prior = [b for b in frame.closed_between(start, touch) if b[0] + frame.seconds <= touch]
    while prior and prior[-1][3] <= high and prior[-1][2] >= low:
      prior.pop()
    n = episodes(prior, low, high)
    out["fresh"] = "0" if n == 0 else "1" if n == 1 else "2+"
    # Departure: how far price travelled away from the band (in ATR of the structure frame) before coming back: from the zone's formation, else over the 96 bars before the touch.
    leg = frame.closed_between(formed if known else touch - DEPARTURE_BARS * frame.seconds, touch)[-DEPARTURE_BARS:]
    if atr_f and leg:
      extreme = max(b[2] for b in leg) - low if direction == "BUY" else high - min(b[3] for b in leg)
      raw["departure"] = max(0.0, extreme) / atr_f
    if atr_f:
      raw["zone_width"] = (high - low) / atr_f
    components = (payload.get("quality") or {}).get("components") or {}
    age = (touch - formed) / frame.seconds if known else next((float(components[k]) for k in ("level_age_bars", "source_age_bars", "retest_age_bars") if isinstance(components.get(k), (int, float))), None)
    if age is not None:
      raw["zone_age"] = max(0.0, age)
  hinfo = {str(item.get("timeframe")).upper(): item.get("direction") for item in context.get("higher_timeframes") or ()}
  h1_dir = hinfo.get("H1")
  out["h1_trend"] = "neutral" if h1_dir not in ("BUY", "SELL") else "with" if h1_dir == direction else "against"
  out["h4_trend"] = h4_trend(h1, at, direction)
  if low is not None and high is not None:
    recent = h1.closed_between(at - 24 * 3600, at)
    if len(recent) >= 6:
      lo_r, hi_r = min(b[3] for b in recent), max(b[2] for b in recent)
      if hi_r > lo_r:
        position = ((low + high) / 2 - lo_r) / (hi_r - lo_r)
        out["location"] = "with" if (position < 0.5) == (direction == "BUY") else "against"
    if fill is not None:
      out["entry_depth"] = fxr1.entry_location(direction, fill, low, high)
  r = room_r(payload)
  out["room"] = None if r is None else "<1" if r < 1 else "1-2" if r < 2 else "2-3" if r < 3 else ">3"
  if low is not None and high is not None and atr_f:
    pad = 0.25 * atr_f
    others = published.near(symbol, direction, at, low - pad, high + pad, atr_f, own_id)
    handle = HANDLE.get(symbol, 0.005)
    rounds = 1 if (int((high + pad) // handle) * handle >= low - pad) else 0
    n = others + rounds
    out["confluence"] = "0" if n == 0 else "1" if n == 1 else "2+"
  window = frame.closed_between(at - SWEEP_WINDOW * frame.seconds, at)
  before = frame.closed_between(at - (SWEEP_WINDOW + SWEEP_LOOKBACK) * frame.seconds, at - SWEEP_WINDOW * frame.seconds)
  midnight = at - at % 86400
  session_bars = [b for b in frame.closed_between(midnight, at - SWEEP_WINDOW * frame.seconds)]
  if window and (before or session_bars):
    pool = before + session_bars
    out["sweep"] = "yes" if ((min(b[3] for b in window) < min(b[3] for b in pool)) if direction == "BUY" else (max(b[2] for b in window) > max(b[2] for b in pool))) else "no"
  codes = [e if isinstance(e, str) else e.get("code", "") for e in payload.get("evidence") or ()]
  out["sweep_evidence"] = "yes" if any("sweep" in c or "swept" in c for c in codes) else "no"
  out["session"] = fxr1.session_of(at)
  out["news"] = "yes" if fxr1.near_news(at, symbol, events) else "no"
  out["pattern"] = confirmation.get("pattern")
  out["vol"] = bars.regime(at)
  out["_raw"] = raw
  return out


class Published:
  """Every published setup of a symbol, for level confluence: those already published at the as-of time and still open, same direction, band within the pad, one per distinct zone."""

  def __init__(self):
    self.by_symbol: dict[str, list] = collections.defaultdict(list)
    self.sorted = False

  def add(self, payload: dict) -> None:
    zone = payload.get("entry") or {}
    if zone.get("low") is None or zone.get("high") is None:
      return
    self.by_symbol[str(payload["symbol"]).upper()].append((as_of(payload), int(payload.get("expires_at") or 0), payload["direction"], float(zone["low"]), float(zone["high"]),
                                                          str(payload.get("strategy")), payload["id"]))
    self.sorted = False

  def near(self, symbol: str, direction: str, at: float, low: float, high: float, atr: float, own_id: str) -> int:
    if not self.sorted:
      for rows in self.by_symbol.values():
        rows.sort()
      self.sorted = True
    rows = self.by_symbol.get(symbol, [])
    own = next((r for r in rows if r[6] == own_id), None)
    own_key = None if own is None else (own[5], round(own[3] / (0.1 * atr)), round(own[4] / (0.1 * atr)))
    keys = set()
    start = bisect.bisect_left(rows, (at - 86400,))
    for row in rows[start:bisect.bisect_right(rows, (at, 10**12))]:
      made, expires, d, rl, rh, strategy, oid = row
      if oid == own_id or d != direction or expires <= at or rh < low or rl > high:
        continue
      keys.add((strategy, round(rl / (0.1 * atr)), round(rh / (0.1 * atr))))
    keys.discard(own_key)
    return len(keys)


# ---------------------------------------------------------------------------------------------------------------------------------- the rule

FACTOR_VALUES = {
  "fresh": ["0", "1", "2+"], "h1_trend": ["with", "against", "neutral"], "h4_trend": ["with", "against", "neutral"], "location": ["with", "against"], "frame": ["M5", "M15", "H1"],
  "departure": ["low", "mid", "high"], "zone_width": ["low", "mid", "high"], "entry_depth": ["shallow", "middle", "deep", "beyond"], "zone_age": ["low", "mid", "high"],
  "room": ["<1", "1-2", "2-3", ">3"], "confluence": ["0", "1", "2+"], "sweep": ["yes", "no"], "sweep_evidence": ["yes", "no"], "session": ["asia", "london", "ny", "late"],
  "news": ["yes", "no"], "pattern": None, "vol": ["low", "mid", "high"], "sl60_case": ["a", "b", "c", "d"],
}
# Pre-registered: id, factor, the values that make the side, predicted sign of (side - rest).
HYPOTHESES = [
  ("H1", "fresh", ("0",), +1, "freshness = 0 (first touch)"),
  ("H2", "h1_trend", ("against",), -1, "H1 trend = against"),
  ("H3", "location", ("against",), -1, "location = against"),
  ("H4", "frame", ("M5",), -1, "structure frame = M5"),
  ("H5", "departure", ("high",), +1, "departure = top tercile"),
  ("H6", "room", ("<1", "1-2"), -1, "room < 2R"),
  ("H7", "confluence", ("1", "2+"), +1, "level confluence >= 1"),
  ("H8", "sweep", ("yes",), +1, "liquidity sweep = yes"),
]


def mean(rows) -> float | None:
  rows = list(rows)
  return sum(r["r"] for r in rows) / len(rows) if rows else None


def by_day(rows):
  out = collections.defaultdict(lambda: [0.0, 0])
  for r in rows:
    out[r["day"]][0] += r["r"]
    out[r["day"]][1] += 1
  return out


def diff_ci(side, rest, seed: int = 1):
  """mean(side) - mean(rest) and its 90% day-bootstrap interval (the same resampled days for both)."""
  if not side or not rest:
    return None, None
  a, b = by_day(side), by_day(rest)
  days = [(a.get(d, (0.0, 0)), b.get(d, (0.0, 0))) for d in sorted(set(a) | set(b))]
  point = mean(side) - mean(rest)
  if len(days) < 2:
    return point, None
  rng, out = random.Random(seed), []
  for _ in range(DRAWS):
    s1 = c1 = s2 = c2 = 0
    for (x, n), (y, m) in rng.choices(days, k=len(days)):
      s1, c1, s2, c2 = s1 + x, c1 + n, s2 + y, c2 + m
    if c1 and c2:
      out.append(s1 / c1 - s2 / c2)
  out.sort()
  return (point, (out[int(0.05 * len(out))], out[int(0.95 * len(out)) - 1])) if out else (point, None)


def once_per_thesis(rows):
  seen, out = set(), []
  for r in sorted(rows, key=lambda r: r["at"]):
    if r["thesis"] not in seen:
      seen.add(r["thesis"])
      out.append(r)
  return out


def partition(rows, factor: str, values: tuple[str, ...]):
  known = [r for r in rows if r["f"].get(factor) is not None]
  side = [r for r in known if r["f"][factor] in values]
  return side, [r for r in known if r["f"][factor] not in values]


def verdict_of(by_split: dict, factor: str, values: tuple[str, ...], sign: int) -> dict:
  """The rule, evaluated in the order a reader would check it, and stopping at the first failure. ``by_split``: {"D": rows, "A": rows, "B": rows} of one strategy group.
  CONFIRMED needs all five; LIVE THIN is the same with fewer than 15 live trades on a side (the sign alone counts); INSUFFICIENT is a missing sample, not a failed test."""
  cells: dict = {}
  for name in ("D", "A", "B"):
    side, rest = partition(by_split.get(name, []), factor, values)
    point = ci = None
    cells[name] = {"side": side, "rest": rest, "n_side": len(side), "n_rest": len(rest), "mean_side": mean(side), "mean_rest": mean(rest)}
    cells[name]["delta"] = None if not side or not rest else mean(side) - mean(rest)
  out = {"cells": cells, "verdict": None, "why": ""}

  def finish(verdict: str, why: str) -> dict:
    out["verdict"], out["why"] = verdict, why
    return out

  def agree(delta) -> bool:
    return delta is not None and delta * sign > 0

  d = cells["D"]
  if d["n_side"] < MIN_DISCOVERY_SIDE or d["n_rest"] < MIN_DISCOVERY_SIDE:
    return finish("INSUFFICIENT", f"discovery side {d['n_side']} / rest {d['n_rest']} (needs {MIN_DISCOVERY_SIDE} each)")
  if not agree(d["delta"]):
    return finish("REJECTED", f"discovery has the wrong sign ({d['delta']:+.3f}R)")
  a = cells["A"]
  if a["n_side"] < MIN_CONFIRM_SIDE or a["n_rest"] < MIN_CONFIRM_SIDE:
    return finish("INSUFFICIENT", f"confirmation A side {a['n_side']} / rest {a['n_rest']}")
  if not agree(a["delta"]):
    return finish("REJECTED", f"confirmation A has the wrong sign ({a['delta']:+.3f}R)")
  point, ci = diff_ci(a["side"], a["rest"])
  a["ci"] = ci
  if ci is None or not (ci[0] > 0 if sign > 0 else ci[1] < 0):
    return finish("REJECTED", f"confirmation A interval {fmt_ci(ci)} includes 0")
  b = cells["B"]
  if b["n_side"] < MIN_CONFIRM_SIDE or b["n_rest"] < MIN_CONFIRM_SIDE:
    return finish("INSUFFICIENT", f"live B side {b['n_side']} / rest {b['n_rest']}")
  if not agree(b["delta"]):
    return finish("REJECTED", f"live B has the wrong sign ({b['delta']:+.3f}R)")
  thin = b["n_side"] < MIN_LIVE_SIDE or b["n_rest"] < MIN_LIVE_SIDE
  if not thin:
    point, ci = diff_ci(b["side"], b["rest"])
    b["ci"] = ci
    if ci is None or not (ci[0] > 0 if sign > 0 else ci[1] < 0):
      return finish("REJECTED", f"live B interval {fmt_ci(ci)} includes 0")
  for name in ("A", "B"):
    side, rest = cells[name]["side"], cells[name]["rest"]
    kept, everyone = (rest if sign < 0 else side), side + rest
    if not (mean(kept) > mean(everyone)):
      return finish("REJECTED", f"removing the worse side does not raise the mean R in {name}")
  for name in ("D", "A", "B"):
    side, rest = partition([r for r in once_per_thesis(by_split.get(name, []))], factor, values)
    delta = None if not side or not rest else mean(side) - mean(rest)
    cells[name]["once"] = delta
    if not agree(delta):
      return finish("REJECTED", f"counted once per thesis the difference loses its sign in {name} ({delta if delta is None else format(delta, "+.3f")}R)")
  return finish("LIVE THIN" if thin else "CONFIRMED", "all five conditions hold" + (f"; live B has {b['n_side']} / {b['n_rest']} trades (sign only)" if thin else ""))


# --------------------------------------------------------------------------------------------------------------------------------- loading

def label_replay(plans_spec: list[str], envelope_glob: str, captures: dict[str, dict]) -> tuple[list[dict], Published, dict, dict]:
  published, payloads = Published(), {}
  for path in sorted(glob.glob(envelope_glob)):
    for raw in open(path):
      event = json.loads(raw)
      if event.get("event_type") != "analysis.opportunity.v1":
        continue
      payload = event["payload"]
      if payload["id"] not in payloads:
        payloads[payload["id"]] = payload
        published.add(payload)
  counts: dict = collections.Counter()
  setups = []
  bars_by_symbol = {symbol: Bars(cap["timeframes"]) for symbol, cap in captures.items()}
  for item in plans_spec:
    symbol, pattern = item.split("=", 1)
    tick, pip, spread = SYMBOLS[symbol]
    M.TICK, M.PIP = tick, pip
    raw_bars = captures[symbol]["timeframes"]["M1"]
    times = [b[0] for b in raw_bars]
    params = M.Params(spread=spread, delay=0, tp_first=False, risk_weight=0.333, risk_since=10**12)
    seen = set()
    for path in sorted(glob.glob(pattern)):
      for raw in open(path):
        row = json.loads(raw)
        oid = row["go_opportunity_id"]
        if oid in seen:
          continue
        seen.add(oid)
        strategy = row["go_strategy"]
        if row["kind"] != "plan" or row.get("exposure_lane") != "standard" or strategy not in STANDARD:
          continue
        payload = payloads.get(oid)
        if payload is None:
          counts["no_envelope"] += 1
          continue
        at = as_of(payload)
        which = split_of(at, "replay")
        if which is None:
          continue
        counts["published_plans"] += 1
        spec = M.spec_from_plan(row, at=row["created_at"])
        result = M.simulate(spec, raw_bars, params, times)
        if spec.kind == "single_limit" and result.filled and result.filled_at >= spec.expires:
          result = M.Result()
        if not result.filled:
          counts["not_filled"] += 1
          continue
        setups.append({
          "source": "replay", "split": which, "symbol": symbol, "strategy": strategy, "direction": payload["direction"], "id": oid, "thesis": row["thesis_id"], "at": at,
          "day": dt.datetime.fromtimestamp(at, UTC).date().isoformat(), "r": result.r, "tp1": result.targets_booked >= 1, "fill": result.entry, "payload": payload,
          "sl60_case": (row.get("admission") or {}).get("sl60_case"),
        })
  return setups, published, bars_by_symbol, dict(counts)


def label_live(deals: str, books_path: str | None, db_url: str | None, captures: dict[str, dict], bars_by_symbol: dict[str, Bars]) -> tuple[list[dict], dict, list]:
  broker = par1_broker.load(deals)
  plans = [p for p in par1_broker.plans(broker) if p["lane"] in ("go", "auto") and SPLITS["B"][0] <= p["opened"] < SPLITS["B"][1]]
  if books_path:
    data = json.load(open(books_path))
    data["events"] = [(int(a), str(b)) for a, b in data["events"] or ()]
  else:
    import asyncio
    data = asyncio.run(fxr1.read_books(db_url, SPLITS["B"][0], SPLITS["B"][1]))
  by_id = {row["group_id"]: row for row in data["books"] or ()}
  raw_bars = {symbol: cap["timeframes"] for symbol, cap in captures.items()}
  counts: dict = collections.Counter(broker_plans=len(plans))
  setups = []
  for plan in plans:
    book = by_id.get(plan["plan_id"])
    if book is None or not book.get("strategy"):
      counts["not_joined"] += 1
      continue
    strategy = book["strategy"]
    if strategy not in STANDARD:
      counts["other_lane_or_strategy"] += 1
      continue
    if not book.get("envelope"):
      counts["no_envelope"] += 1
      continue
    symbol = str(book["symbol"]).upper()
    trade = fxr1.build_trade(plan, {**book, "tp1": fxr1.first_target(book.get("plan"))}, raw_bars.get(symbol, {}), data["events"])
    if trade.r is None:
      counts["no_risk_amount"] += 1
      continue
    payload = (json.loads(book["envelope"]).get("payload")) or {}
    admission = json.loads(book["admission"]) if book.get("admission") else {}
    setups.append({
      "source": "live", "split": "B", "symbol": symbol, "strategy": strategy, "direction": plan["direction"], "id": payload.get("id"), "thesis": book.get("thesis_id") or plan["plan_id"],
      "at": plan["opened"], "day": par1_broker.trading_day(plan["opened"]).isoformat(), "r": trade.r, "tp1": trade.path != "stop_before_tp1", "fill": plan["entry"], "payload": payload,
      "sl60_case": admission.get("sl60_case"), "net_usd": trade.net_usd,
    })
  counts["joined"] = len(setups)
  return setups, dict(counts), data["events"]


def attach_factors(setups: list[dict], bars_by_symbol: dict[str, Bars], published: Published, events: list) -> None:
  for s in setups:
    s["f"] = compute_factors(s["payload"], s["symbol"], s["direction"], bars_by_symbol[s["symbol"]], published, s["fill"], events, s["id"])
    s["f"]["sl60_case"] = s["sl60_case"] if s["symbol"] == "XAU" else None
  # Terciles are cut on the Discovery replay setups of each group and then applied unchanged to A and B.
  for name in ("departure", "zone_width", "zone_age"):
    cuts: dict = {}
    for group in GROUPS:
      values = sorted(s["f"]["_raw"][name] for s in setups if s["split"] == "D" and GROUP_OF[s["strategy"]] == group and name in s["f"]["_raw"])
      cuts[group] = (values[len(values) // 3], values[2 * len(values) // 3]) if len(values) >= 30 else None
    for s in setups:
      value, cut = s["f"]["_raw"].get(name), cuts[GROUP_OF[s["strategy"]]]
      s["f"][name] = None if value is None or cut is None else "low" if value < cut[0] else "mid" if value < cut[1] else "high"
    s_cuts = {g: (None if c is None else [round(c[0], 3), round(c[1], 3)]) for g, c in cuts.items()}
    attach_factors.cuts = getattr(attach_factors, "cuts", {}) | {name: s_cuts}


# --------------------------------------------------------------------------------------------------------------------------------- the report

def groups_of(setups: list[dict], min_strategy: int = 30) -> dict[str, dict[str, list[dict]]]:
  """{group name: {split: rows}} for the three groups and each strategy with at least ``min_strategy`` discovery setups."""
  out = {}
  for group, members in GROUPS.items():
    out[group] = {sp: [s for s in setups if s["split"] == sp and s["strategy"] in members] for sp in ("D", "A", "B")}
  for strategy in STANDARD:
    rows = {sp: [s for s in setups if s["split"] == sp and s["strategy"] == strategy] for sp in ("D", "A", "B")}
    if len(rows["D"]) >= min_strategy:
      out[strategy] = retercile(rows)
  return out


TERCILES = ("departure", "zone_width", "zone_age")


def retercile(rows: dict[str, list[dict]]) -> dict[str, list[dict]]:
  """A strategy alone is cut at its own Discovery terciles (the group cut would leave some strategies without a top tercile); A and B use the same cut."""
  cuts = {}
  for name in TERCILES:
    values = sorted(r["f"]["_raw"][name] for r in rows["D"] if name in r["f"]["_raw"])
    cuts[name] = (values[len(values) // 3], values[2 * len(values) // 3]) if len(values) >= 30 else None
  out = {}
  for split, items in rows.items():
    out[split] = []
    for r in items:
      f = dict(r["f"])
      for name in TERCILES:
        value, cut = f["_raw"].get(name), cuts[name]
        f[name] = None if value is None or cut is None else "low" if value < cut[0] else "mid" if value < cut[1] else "high"
      out[split].append({**r, "f": f})
  return out


def stat_line(rows: list[dict], weeks: float) -> list:
  if not rows:
    return [0, "", "", "", "", ""]
  n = len(rows)
  return [n, f"{100 * sum(r['r'] > 0 for r in rows) / n:.0f}", f"{100 * sum(r['tp1'] for r in rows) / n:.0f}", f"{mean(rows):+.3f}", f"{sum(r['r'] for r in rows):+.1f}", f"{n / weeks:.1f}"]


def fmt_ci(ci) -> str:
  return "–" if not ci else f"[{ci[0]:+.2f}, {ci[1]:+.2f}]"


def table(header: list[str], rows: list[list]) -> str:
  return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows])


WEEKS = {name: (end - start) / (7 * 86400) for name, (start, end) in SPLITS.items()}


def combined(rows: list[dict], rules: list[tuple]) -> list[dict]:
  """Keep a setup unless a CONFIRMED rule knows it is on the worse side (unknown values are kept)."""
  kept = []
  for r in rows:
    drop = False
    for factor, values, sign in rules:
      value = r["f"].get(factor)
      if value is None:
        continue
      inside = value in values
      drop = drop or (sign < 0 and inside) or (sign > 0 and not inside)
    if not drop:
      kept.append(r)
  return kept


CROSS_OWNER = ("algo-bot/app/autotrade/go_opportunity_policy.py", "build_strategy_match")
OWNER = {
  "fresh": (r"[Tt]ouch|[Ff]resh|zoneTouches", None), "departure": (r"[Dd]eparture|[Ii]mpulse", None), "zone_width": (r"[Ww]idth|[Ee]ntryZone|[Zz]one", None),
  "zone_age": (r"[Aa]ge|[Ee]xpir|[Ff]resh", None), "entry_depth": (r"deepEntryPips|entryPlan|EntryPlan|[Ee]ntryLocation", None), "pattern": (r"evaluateConfirmation|confirmReaction|[Cc]onfirmation", None),
  "frame": (r"[Ss]tructureTimeframe|structure_timeframes|[Ff]rames", None), "sweep": (r"[Ss]weep|[Ll]iquidity", None), "sweep_evidence": (r"[Ss]weep|[Ll]iquidity", None),
  "room": (r"[Rr]oom|[Bb]arrier", None), "confluence": (None, CROSS_OWNER), "h1_trend": (None, CROSS_OWNER), "h4_trend": (None, CROSS_OWNER), "location": (None, CROSS_OWNER),
  "session": (None, ("algo-bot/app/autotrade/killzone.py", "classify_killzone")), "news": (None, ("algo-bot/app/autotrade/worker.py", "_news_guard_hit")),
  "vol": (None, CROSS_OWNER), "sl60_case": (None, ("algo-bot/app/autotrade/risk_capped_entry.py", "refine_entry_zone")),
}


def owner_of(repo: Path | None, group: str, factor: str) -> str:
  pattern, algo = OWNER.get(factor, (None, CROSS_OWNER))
  members = GROUPS.get(group, (group,))
  places = []
  for strategy in members:
    place = fxr1.locate(repo, strategy, pattern, algo)
    if place not in places:
      places.append(place)
  return "; ".join(f"`{p}`" for p in places[:4])


def exploration_hypotheses(setups: list[dict]) -> list[tuple]:
  fixed = {(h[1], h[2]) for h in HYPOTHESES}
  out = []
  for factor, values in FACTOR_VALUES.items():
    seen = values or sorted({s["f"].get(factor) for s in setups if s["f"].get(factor)})
    for value in seen:
      if (factor, (value,)) not in fixed:
        out.append((f"x:{factor}={value}", factor, (value,)))
  return out


def build_report(setups: list[dict], counts: dict, live_counts: dict, replay_counts: dict, repo: Path | None, header: list[str]) -> tuple[str, dict]:
  groups = groups_of(setups)
  lines = list(header)
  # 1. counts
  lines += ["## 1. Data", "", f"Replay: {replay_counts.get('published_plans', 0)} published standard plans, {replay_counts.get('not_filled', 0)} never filled in the model, "
            f"{replay_counts.get('no_envelope', 0)} without an envelope. Live broker plans 29 Sep - 18 Dec: {live_counts.get('broker_plans', 0)}; joined to plan snapshot and envelope: "
            f"{live_counts.get('joined', 0)}; not joined (before the snapshot table, or another lane): {live_counts.get('not_joined', 0)}; other lane or strategy: "
            f"{live_counts.get('other_lane_or_strategy', 0)}; no risk amount: {live_counts.get('no_risk_amount', 0)}.", ""]
  table_rows = []
  for strategy in STANDARD:
    row = [strategy]
    for sp in ("D", "A", "B"):
      mine = [s for s in setups if s["split"] == sp and s["strategy"] == strategy]
      row.append(len(mine))
    xau = sum(1 for s in setups if s["strategy"] == strategy and s["symbol"] == "XAU")
    row.append(f"{xau} XAU / {sum(1 for s in setups if s['strategy'] == strategy) - xau} FX")
    table_rows.append(row)
  lines += [table(["strategy", "D replay", "A replay", "B live", "symbols (all splits)"], table_rows), ""]
  rows = []
  for strategy in STANDARD:
    row = [strategy]
    for symbol in SYMBOLS:
      counts_ds = [sum(1 for s in setups if s["strategy"] == strategy and s["symbol"] == symbol and s["split"] == sp) for sp in ("D", "A", "B")]
      row.append("/".join(str(c) for c in counts_ds) if any(counts_ds) else "")
    rows.append(row)
  lines += ["Per symbol (D / A / B):", "", table(["strategy", *SYMBOLS], rows), ""]
  coverage = []
  for factor in FACTOR_VALUES:
    row = [factor]
    for sp in ("D", "A", "B"):
      mine = [s for s in setups if s["split"] == sp]
      row.append(f"{100 * sum(1 for s in mine if s['f'].get(factor) is not None) / len(mine):.0f}%" if mine else "")
    coverage.append(row)
  lines += ["Factor coverage (share of setups for which the factor could be computed causally):", "", table(["factor", "D", "A", "B"], coverage), "",
            "Tercile cut points (departure, zone width in ATR; zone age in bars), fitted on the Discovery setups of each group and applied unchanged to A and B: `" + json.dumps(attach_factors.cuts) + "`", ""]
  # 2. baselines
  lines += ["## 2. Baseline per group", ""]
  rows = []
  for name, by_split in groups.items():
    for sp in ("D", "A", "B"):
      rows.append([name, sp, *stat_line(by_split[sp], WEEKS[sp])])
  lines += [table(["group", "split", "n", "win %", "TP1 %", "mean R", "net R", "per week"], rows), ""]
  # 3. hypotheses
  results, confirmed = {}, collections.defaultdict(list)
  lines += ["## 3. Pre-registered hypotheses", "", "Side vs rest (n, mean R); ΔR = side - rest with its 90% day-bootstrap interval (confirmation only: the interval is computed once a test reaches it).", ""]
  rows = []
  for hid, factor, values, sign, label in HYPOTHESES:
    for name, by_split in groups.items():
      res = verdict_of(by_split, factor, values, sign)
      results[(hid, name)] = res
      cells = res["cells"]
      for c in cells.values():
        if "ci" not in c and c["side"] and c["rest"]:
          c["ci"] = diff_ci(c["side"], c["rest"])[1]
      row = [hid, label, name, "better" if sign > 0 else "worse"]
      for sp in ("D", "A", "B"):
        c = cells[sp]
        row.append(f"{c['n_side']} @ {c['mean_side']:+.2f} vs {c['n_rest']} @ {c['mean_rest']:+.2f}: {c['delta']:+.2f} {fmt_ci(c.get('ci'))}" if c["delta"] is not None else f"{c['n_side']} / {c['n_rest']}")
      row.append(f"**{res['verdict']}**: {res['why']}")
      rows.append(row)
      if res["verdict"] in ("CONFIRMED", "LIVE THIN"):
        confirmed[name].append((hid, factor, values, sign, res["verdict"]))
  lines += [table(["id", "hypothesis", "group", "predicted", "D", "A", "B", "verdict"], rows), ""]
  # near misses: the predicted sign in all three splits, but a condition failed
  near = []
  for hid, factor, values, sign, label in HYPOTHESES:
    for name in groups:
      res = results[(hid, name)]
      deltas = [res["cells"][sp]["delta"] for sp in ("D", "A", "B")]
      if res["verdict"] not in ("CONFIRMED", "LIVE THIN") and all(d is not None and d * sign > 0 for d in deltas) and res["cells"]["D"]["n_side"] >= MIN_DISCOVERY_SIDE:
        near.append([hid, label, name, *(f"{d:+.2f}" for d in deltas), res["why"]])
  lines += ["## 3a. Near misses: the predicted sign in D, A and B, but a condition of the rule failed", "",
            table(["id", "hypothesis", "group", "ΔR D", "ΔR A", "ΔR B", "why it is not confirmed"], near) if near else "None.", ""]
  # exploration
  lines += ["## 3b. Exploration: every other factor value, same rule, sign taken from Discovery", "",
            "**CANDIDATE (not pre-registered)** rows pass all five conditions. Several hundred tests are run, so some pass by chance: read them as leads for the next study, not as findings.", ""]
  cand_rows, tested = [], 0
  for xid, factor, values in exploration_hypotheses(setups):
    for name, by_split in groups.items():
      side, rest = partition(by_split["D"], factor, values)
      if len(side) < MIN_DISCOVERY_SIDE or len(rest) < MIN_DISCOVERY_SIDE or mean(side) == mean(rest):
        continue
      sign = 1 if mean(side) > mean(rest) else -1
      tested += 1
      res = verdict_of(by_split, factor, values, sign)
      if res["verdict"] in ("CONFIRMED", "LIVE THIN"):
        cells = res["cells"]
        cand_rows.append([name, f"{factor} = {values[0]}", "better" if sign > 0 else "worse", *(f"{cells[sp]['n_side']}/{cells[sp]['n_rest']}: {cells[sp]['delta']:+.2f}" for sp in ("D", "A", "B")),
                          f"CANDIDATE ({res['verdict']})"])
        results[(xid, name)] = res
  lines += [f"{tested} exploratory tests had 30+ setups on each side in Discovery and were taken through the rule.", "",
            table(["group", "factor = value", "predicted (from D)", "D", "A", "B", "verdict"], cand_rows) if cand_rows else "No exploration row passes all five conditions.", ""]
  # 4. combined
  lines += ["## 4. Combined filter (CONFIRMED rows only)", ""]
  summary = {}
  rows = []
  for name, rules in confirmed.items():
    sure = [(f, v, s) for _, f, v, s, verdict in rules if verdict == "CONFIRMED"]
    if not sure:
      continue
    by_split = groups[name]
    for sp in ("D", "A", "B"):
      before = by_split[sp]
      after = combined(before, sure)
      if not before:
        continue
      net_b, net_a = sum(r["r"] for r in before), sum(r["r"] for r in after)
      ok = bool(after) and mean(after) > mean(before) and (len(after) >= 0.4 * len(before) if net_b <= 0 else net_a >= 0.4 * net_b)
      rows.append([name, sp, f"{len(after)} / {len(before)} ({100 * len(after) / len(before):.0f}%)", f"{mean(before):+.3f} -> {mean(after) if after else 0:+.3f}", f"{net_b:+.1f} -> {net_a:+.1f}",
                   f"{len(before) / WEEKS[sp]:.1f} -> {len(after) / WEEKS[sp]:.1f}", "pass" if ok else "FAIL"])
      summary[f"{name}:{sp}"] = {"kept": len(after), "of": len(before), "ok": ok}
  lines += [table(["group", "split", "kept", "mean R", "net R", "per week", "quality check"], rows) if rows else "No hypothesis is CONFIRMED, so there is no filter to apply.", "",
            "Quality check: the kept set has the higher mean R AND at least 40% of today's net R (when today's net R is not positive: at least 40% of the trades).", ""]
  # 5. owners
  lines += ["## 5. Where each CONFIRMED row would be fixed (not implemented)", ""]
  owners = [f"- {name} {hid} ({factor} in {list(values)}, {'better' if sign > 0 else 'worse'}): {owner_of(repo, name, factor)}"
            for name, rules in confirmed.items() for hid, factor, values, sign, verdict in rules if verdict == "CONFIRMED"]
  lines += owners or ["- none"]
  lines += ["", "## 6. Caveats", "",
            "- The execution model is valid for differences between groups only (PAR1c: it failed its absolute hold-out). The day brake and Go's barrier book are not reproduced; replay setups are not arbitrated, so one thesis can appear in several plans (the once-per-thesis check handles this).",
            "- Replay stops at the capture end (18 Dec), so \"now\" is 18 Dec; the deal export ends 19 Dec. Live trades before about 23 Oct have no plan snapshot or envelope and cannot be joined (counted above).",
            "- H4 trend is a Python swing reading of H4 bars built from H1 (the engine does not publish H4). Level confluence counts the replay's published setups of the same symbol; for live trades"
            " the other setups are the REPLAY's published ones at the same time (the production envelope store was not read for them), so live confluence is an approximation.",
            "- The sweep factor is computed from bars (a swing or session extreme taken within three bars of the reaction); `sweep_evidence` is Go's own sweep evidence code. Round handles are every 50 pips.",
            "- Scalp lane strategies, Trendline and manual /algo are not studied."]
  return "\n".join(lines) + "\n", {"results": {f"{k[0]}|{k[1]}": {"verdict": v["verdict"], "why": v["why"]} for k, v in results.items()}, "combined": summary}


# --------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  # --- splits do not overlap and tile the replay window
  assert SPLITS["D"][1] == SPLITS["A"][0] and SPLITS["D"][0] < SPLITS["D"][1] < SPLITS["A"][1] <= WINDOW_END
  assert split_of(DISCOVERY_END - 1, "replay") == "D" and split_of(DISCOVERY_END, "replay") == "A" and split_of(WINDOW_END, "replay") is None
  assert split_of(LIVE_START, "live") == "B" and split_of(LIVE_START - 1, "live") is None
  assert set(GROUP_OF) == set(STANDARD) and all(sum(s in m for m in GROUPS.values()) == 1 for s in STANDARD)

  # --- causality: poison every bar that had not closed at the as-of time and nothing may move
  base = 1_790_000_000 - 1_790_000_000 % 14400
  rng = random.Random(7)

  def synth(seconds: int, count: int, start: float, price: float = 100.0) -> list[list[float]]:
    out, p = [], price
    for i in range(count):
      p += rng.uniform(-1, 1)
      out.append([start + i * seconds, p, p + rng.uniform(0.2, 1.5), p - rng.uniform(0.2, 1.5), p + rng.uniform(-0.5, 0.5), 10])
    return out

  frames = {"M5": synth(300, 4000, base - 3000 * 300), "M15": synth(900, 1500, base - 1000 * 900), "H1": synth(3600, 900, base - 700 * 3600)}
  payload = {
    "id": "opp_t", "symbol": "XAU", "strategy": "demand", "direction": "BUY", "timeframe": "M5", "structure_timeframe": "M5", "created_at": base + 100 * 300, "formed_at": base + 60 * 300,
    "expires_at": base + 5 * 86400, "entry": {"low": 99.0, "high": 100.5}, "structure": {"timeframe": "M5", "formed_at": base + 60 * 300},
    "technical_context": {"higher_timeframes": [{"timeframe": "H1", "direction": "SELL"}], "confirmation": {"touch_bar_time": base + 100 * 300, "pattern": "engulfing"}},
    "quality": {"components": {"effective_room_r": 1.5}}, "evidence": [{"code": "m5_demand_prior_sweep"}],
  }
  now = as_of(payload)

  def factors_of(frame_set) -> dict:
    out = compute_factors(payload, "XAU", "BUY", Bars(frame_set), Published(), 100.0, [], "opp_t")
    out.pop("vol", None)  # the regime is read after the as-of bar; checked on its own below
    return out

  clean = factors_of(frames)
  poisoned = {name: [list(b) if b[0] + SEC[name] <= now else [b[0], 1e6, 1e6 + 1, -1e6, 1e6, 0] for b in bars] for name, bars in frames.items()}
  assert factors_of(poisoned) == clean, "a factor read a bar that had not closed at the as-of time"
  assert clean["h1_trend"] == "against" and clean["room"] == "1-2" and clean["pattern"] == "engulfing" and clean["sweep_evidence"] == "yes" and clean["frame"] == "M5"
  assert Bars(frames).regime(now) == Bars(poisoned).regime(now)
  frame = Frame(frames["M5"], 300)
  assert frame.last(frames["M5"][10][0] + 300) == 10 and frame.last(frames["M5"][10][0] + 299) == 9

  # --- freshness counts episodes strictly before the touch
  bars = [[0, 1, 5, 4, 4, 1], [300, 1, 5, 3.5, 4, 1], [600, 1, 9, 8, 8, 1], [900, 1, 5, 4, 4, 1], [1200, 1, 5, 4, 4, 1]]
  assert episodes(bars, 3, 4.2) == 2 and episodes(bars, 8.5, 9) == 1 and episodes(bars, 20, 21) == 0

  # --- the rule: fixtures per verdict
  def make(n_side: int, n_rest: int, side_r: float, rest_r: float, value: str = "yes", split: str = "D", days: int = 20, tag: str = ""):
    rows = []
    for i in range(n_side + n_rest):
      inside = i < n_side
      rows.append({"r": (side_r if inside else rest_r) + ((i * 7919) % 13 - 6) / 10, "day": f"2026-10-{1 + i % days:02d}", "thesis": f"{tag}{split}{i}", "at": i, "f": {"sweep": value if inside else "no"}, "strategy": "demand",
                   "tp1": True})
    return rows

  good = {"D": make(40, 40, 0.3, -0.1), "A": make(60, 60, 0.3, -0.1, split="A"), "B": make(40, 40, 0.3, -0.1, split="B")}
  assert verdict_of(good, "sweep", ("yes",), +1)["verdict"] == "CONFIRMED"
  assert verdict_of(good, "sweep", ("yes",), -1)["verdict"] == "REJECTED"  # the predicted direction is wrong
  thin = {**good, "B": make(6, 6, 0.3, -0.1, split="B")}
  assert verdict_of(thin, "sweep", ("yes",), +1)["verdict"] == "LIVE THIN"
  assert verdict_of({**good, "D": make(10, 40, 0.3, -0.1)}, "sweep", ("yes",), +1)["verdict"] == "INSUFFICIENT"
  assert verdict_of({**good, "B": []}, "sweep", ("yes",), +1)["verdict"] == "INSUFFICIENT"
  assert verdict_of({**good, "B": make(40, 40, -0.3, 0.1, split="B")}, "sweep", ("yes",), +1)["verdict"] == "REJECTED"
  assert verdict_of({**good, "A": make(60, 60, 0.30, 0.29, split="A")}, "sweep", ("yes",), +1)["verdict"] == "REJECTED"  # the interval includes 0
  # one thesis repeated: the side is one trade, so the difference once per thesis keeps the sign only when that trade is good, and here it is not
  repeated = {sp: [{**r, "thesis": "same"} for r in rows] for sp, rows in good.items()}
  assert verdict_of(repeated, "sweep", ("yes",), +1)["verdict"] in ("REJECTED", "INSUFFICIENT")
  # a combined filter keeps unknown values, and a "better" rule keeps only the side
  rows = make(3, 3, 0.3, -0.1)
  rows[0]["f"]["sweep"] = None
  assert len(combined(rows, [("sweep", ("yes",), +1)])) == 3 and len(combined(rows, [("sweep", ("yes",), -1)])) == 4
  # the confluence counter excludes the setup's own zone and expired or opposite setups
  pub = Published()
  mk = lambda oid, d, low, high, expires, made=base: {"id": oid, "symbol": "XAU", "strategy": "fvg", "direction": d, "timeframe": "M5", "created_at": made, "expires_at": expires,
                                                     "entry": {"low": low, "high": high}}
  pub.add(mk("a", "BUY", 99.0, 100.5, base + 1000))
  pub.add(mk("b", "BUY", 99.2, 100.0, base + 5000))
  pub.add(mk("c", "SELL", 99.2, 100.0, base + 5000))
  pub.add(mk("d", "BUY", 99.2, 100.0, base + 5000, made=base + 400))
  assert pub.near("XAU", "BUY", base + 600, 98.0, 101.0, 1.0, "a") == 1  # b yes; c wrong side; d not yet published; a is itself
  assert pub.near("XAU", "BUY", base + 1200, 98.0, 101.0, 1.0, "z") == 1  # a expired; b and d are one zone signalled twice
  # --- the source is the guard: files in, files out; no database access of its own, no SQL that writes, and the only file writes are in main() under --out
  import ast
  import re

  text = Path(__file__).read_text(encoding="utf-8")
  tree = ast.parse(text)
  code = text
  for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "selftest":
      code = code.replace(ast.get_source_segment(text, node) or "", "")
  assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE \w+ SET|CREATE (TABLE|INDEX|VIEW)|ALTER TABLE|DROP TABLE|TRUNCATE TABLE)\b", code)
  assert "asyncpg" not in code and "psycopg" not in code and "subprocess" not in code
  for node in ast.walk(tree):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "mkdir"):
      owner = next(f.name for f in tree.body if isinstance(f, ast.FunctionDef) and f.lineno <= node.lineno <= (f.end_lineno or 0))
      assert owner == "main", f"{node.func.attr} outside main (in {owner})"
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--plans", action="append", default=[], help="SYMBOL=glob of par1_go_plans rows (master geometry), repeatable")
  parser.add_argument("--envelopes", help="glob of the Go replay envelope files")
  parser.add_argument("--capture", action="append", default=[], help="SYMBOL=path of the bar capture (M1, M5, M15, H1), repeatable")
  parser.add_argument("--deals")
  parser.add_argument("--books", help="JSON {books, events}: the rows fxr1_loss_attribution.read_books selects (plus thesis_id and admission), exported read-only")
  parser.add_argument("--db-url", help="instead of --books: run read_books against this read-only URL")
  parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
  parser.add_argument("--out")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not (args.plans and args.envelopes and args.capture and args.deals and (args.books or args.db_url) and args.out):
    sys.exit("--plans, --envelopes, --capture, --deals, --books (or --db-url) and --out are required")
  captures = {}
  for item in args.capture:
    symbol, path = item.split("=", 1)
    captures[symbol] = json.loads(Path(path).read_text(encoding="utf-8"))
  replay, published, bars_by_symbol, replay_counts = label_replay(args.plans, args.envelopes, captures)
  live, live_counts, events = label_live(args.deals, args.books, args.db_url, captures, bars_by_symbol)
  setups = replay + live
  attach_factors(setups, bars_by_symbol, published, [(a, b) for a, b in events])
  header = ["# PR-SEL1: which setups win?", "", f"Replay 1 Sep - {dt.datetime.fromtimestamp(WINDOW_END - 1, UTC):%d %b}: D = before 16 Nov, A = from 16 Nov; B = live broker-settled trades 29 Sep - 18 Dec. "
            "R: replay = PAR1 execution model (differences only), live = broker money over money at risk.", ""]
  report, verdicts = build_report(setups, {}, live_counts, replay_counts, Path(args.repo), header)
  out = Path(args.out)
  out.mkdir(parents=True, exist_ok=True)
  (out / "report.md").write_text(report, encoding="utf-8")
  (out / "verdicts.json").write_text(json.dumps(verdicts, indent=1), encoding="utf-8")
  with open(out / "setups.jsonl", "w", encoding="utf-8") as handle:
    for s in setups:
      handle.write(json.dumps({k: v for k, v in s.items() if k != "payload"} | {"f": {k: v for k, v in s["f"].items() if k != "_raw"}}) + "\n")
  print(report)


if __name__ == "__main__":
  main()
