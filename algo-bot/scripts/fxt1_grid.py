#!/usr/bin/env python3
"""PR-FXT1 Part A4-A6 and the pre-registered rule: what each FX pair's stop, targets, break-even, entry depth and session do to the expectancy, and which of them ships.

Read-only. The inputs are files: the broker bars (``ctrader-feed --export-bars``), the Go replay's envelopes, the Algo Bot planner's plan rows for them (``par1_go_plans.py``,
run once with the stop band opened so that every published setup has its technical stop and entry), the broker deals and the live books. It writes nothing but its report.

What is fixed here, before any result was looked at (they are the study's rules, not parameters fitted to the data):

  splits        D = 1 Jan - 31 Aug 2026 (replay, picks), A = 1 Sep - 18 Dec (replay, confirms), B = live broker-settled trades 29 Sep - 18 Dec.
  population    two planner runs over the same published FX setups of the standard lane. "Today" is the plan rows master really produces (``--master``: the band in force,
                the planner's own entry). The candidates come from a second run with the stop band opened (min 1 pip, max 200, no floor-widening limit), so every setup has its
                technical stop and entry; the stop models are replayed from that. The JPY pairs' planner moves the entry to reach the floor, so the opened world is not the
                band world with a different stop: today is therefore never replayed from the opened world. A band replica of today from the opened world is kept as a
                sensitivity row only (``delta_replica``) and checked against master's plans.
  stop models   band (today) | structural q75 | structural q90 | each structural one with a per-pair ``max_stop_pips`` cap at the p80 of the structural stops seen in D.
                Structural stop = the structure's far edge (Go's invalidation where the setup has none) beyond which the pair x frame's held-penetration quantile (cut on D bars
                only) is added. A stop under 2 pips is refused (the executor cannot hold it). Targets are placed from the same reference entry at k x the stop distance.
  targets       1.0R | 1.5R | 2.0R single | 1R+2R 50/50 (today) | 1R+3R 50/50 | 1R/2R/3R 40/30/30. Break-even none | at 1R | at 1.5R (after the price touches it; a target of
                close ratio 0 stands for a trigger that is not a take-profit). A trigger at or beyond the last target is not a different configuration and is not run.
  entry         FX plans have one entry (``entry.legs`` is empty on every plan row), so ``entry_clips: 2`` does not split an FX entry: single fill and today's setting are the same
                run, and entry is not a free dimension of the combination. A5 shows it, and the fill depth.
  costs         net R = simulated R (spread of the calibrated model inside it) - commission pips / stop pips. Commission only, so the spread is not counted twice.
  rule          per pair the ONE combination with the best mean net R in D among those with at least 60 labelled trades in D (a combination that cannot meet condition 1 is not
                a candidate). It ships only if (1) >= 60 trades in D and >= 30 in A, (2) in A its mean beats today's by > 0 with the day-bootstrap 90% interval's lower end
                above -0.03R, (3) in B (live trades joined to their setups, both configurations replayed) >= 15 trades and the same sign (fewer than 15: sign alone, "live thin";
                none: not shown), (4) counted once per thesis the difference keeps its sign, (5) the net R in A, summed, is not below today's. Otherwise the pair stays as it is.

  python fxt1_grid.py --selftest
"""
from __future__ import annotations

import argparse
import bisect
import collections
import dataclasses
import datetime as dt
import glob
import itertools
import json
import multiprocessing as mp
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fxt1_fx_retune as base  # noqa: E402
import par1_model as M  # noqa: E402

UTC = dt.timezone.utc
FX = base.FX
PIP = base.PIP
TICK = {"EURUSD": 0.00001, "GBPUSD": 0.00001, "USDJPY": 0.001, "GBPJPY": 0.001}
SPREAD = {"EURUSD": 0.0, "GBPUSD": 0.0, "USDJPY": 0.0, "GBPJPY": 0.009}  # price units, the calibrated model (config/instruments.yml price_scale.calibrated_spread_pips)
BAND = {"EURUSD": (12.0, 20.0, None), "GBPUSD": (15.0, 25.0, None), "USDJPY": (18.0, 28.0, 2.0), "GBPJPY": (22.0, 35.0, 2.0)}  # min, max, max floor-widening ratio
STANDARD = ["key_level", "confluence_zone", "supply", "demand", "order_block", "fvg", "ifvg", "crt", "flip_zone", "break_retest", "trendline"]
FLOOR_PIPS = 2.0
TPS = {
  "1.0R": [(1.0, 1.0)], "1.5R": [(1.5, 1.0)], "2.0R": [(2.0, 1.0)],
  "1R+2R": [(1.0, 0.5), (2.0, 0.5)], "1R+3R": [(1.0, 0.5), (3.0, 0.5)], "1/2/3R": [(1.0, 0.4), (2.0, 0.3), (3.0, 0.3)],
}
BES = {"none": None, "1R": 1.0, "1.5R": 1.5}
RULE_SLS = ["band", "q75", "q90", "q75+cap", "q90+cap"]  # the stop models of the pre-registered rule
SLS = RULE_SLS + ["go", "go+cap"]  # Go's own technical stop with no floor (what a stop_envelope with a tiny min would give): reported, never picked by the rule
TODAY = ("band", "1R+2R", "1R")
D_START, A_START, A_END = (int(dt.datetime(2026, m, d, tzinfo=UTC).timestamp()) for m, d in ((1, 1), (9, 1), (12, 19)))
MIN_D, MIN_A, MIN_B, LOWER_BOUND = 60, 30, 15, -0.03
HORIZONS = (4, 8, 24)
SESSION_ORDER = base.SESSIONS


def combos() -> list[tuple[str, str, str]]:
  out = []
  for sl, tp in itertools.product(SLS, TPS):
    last = TPS[tp][-1][0]
    for be, level in BES.items():
      if level is None or level < last - 1e-9:
        out.append((sl, tp, be))
  return out


COMBOS = combos()


def split_of(at: float) -> str | None:
  return "D" if D_START <= at < A_START else "A" if A_START <= at < A_END else None


# ---------------------------------------------------------------------------------------------------------------------------------------- population

def load_setups(symbol: str, env_globs: list[str], plan_globs: list[str], world: str = "open") -> list[dict]:
  """One row per published setup that has a plan row: the base spec of the planner's entry, the reference entry and technical stop, the structural edge, the frame."""
  payloads: dict[str, dict] = {}
  for pattern in env_globs:
    for path in sorted(glob.glob(pattern)):
      for raw in open(path):
        event = json.loads(raw)
        if event.get("event_type") == "analysis.opportunity.v1":
          payloads.setdefault(event["payload"]["id"], event["payload"])
  setups, seen = [], set()
  M.TICK = TICK[symbol]
  for pattern in plan_globs:
    for path in sorted(glob.glob(pattern)):
      for raw in open(path):
        row = json.loads(raw)
        oid = row["go_opportunity_id"]
        if row["kind"] != "plan" or row.get("exposure_lane") != "standard" or row["go_strategy"] not in STANDARD or oid in seen:
          continue
        seen.add(oid)
        payload = payloads.get(oid)
        admission = row.get("admission") or {}
        if payload is None or admission.get("planned_stop_entry_price") is None:
          continue
        at = int(row["created_at"])
        if split_of(at) is None:
          continue
        direction = payload["direction"]
        structure = payload.get("structure") or {}
        edge = structure.get("low" if direction == "BUY" else "high")
        frame = str(payload.get("structure_timeframe") or structure.get("timeframe") or payload.get("timeframe") or "M5").upper()
        zone_low, zone_high = admission.get("planned_entry_zone_low"), admission.get("planned_entry_zone_high")
        setups.append({
          "symbol": symbol, "id": oid, "thesis": row["thesis_id"], "strategy": row["go_strategy"], "frame": frame, "direction": direction, "at": at, "split": split_of(at),
          "spec0": M.spec_from_plan(row, at=at), "ref": float(admission["planned_stop_entry_price"]), "tech": float(admission["planned_base_stop_pips"]),
          "edge": float(edge if edge is not None else payload["invalidation"]["price"]), "has_structure": edge is not None,
          "zone": (float(zone_low), float(zone_high)) if zone_low is not None and zone_high is not None else None, "legs": len((row.get("entry") or {}).get("legs") or []),
          "kind": row["entry"]["type"], "world": world, "actual_pips": float(row["final_stop_pips"]),
          "key": (row["go_strategy"], direction, int(payload.get("created_at") or 0), float(payload["entry"]["low"]), float(payload["entry"]["high"])),
        })
  return setups


def structural_pips(s: dict, model: str, q: dict) -> float | None:
  quantile = (q.get(s["symbol"]) or {}).get(s["frame"])
  if quantile is None:
    return None
  sign = 1 if s["direction"] == "BUY" else -1
  stop = s["edge"] - sign * quantile[model] * PIP[s["symbol"]]
  pips = (s["ref"] - stop) * sign / PIP[s["symbol"]]
  return pips if pips >= FLOOR_PIPS else None


def band_pips(s: dict) -> float | None:
  lo, hi, ratio = BAND[s["symbol"]]
  technical = s["tech"]
  pips = max(technical, lo)
  if pips > hi + 1e-9:
    return None
  if ratio and technical > 0 and pips / technical > ratio + 1e-9:
    return None
  return pips


def stop_pips(s: dict, sl: str, q: dict, caps: dict) -> float | None:
  if sl == "band":
    return band_pips(s)
  model = sl.split("+")[0]
  if model == "go":
    pips = s["tech"] if s["tech"] >= FLOOR_PIPS else None
  else:
    pips = structural_pips(s, model, q)
  if pips is not None and sl.endswith("+cap") and pips > caps.get(s["symbol"], {}).get(model, float("inf")) + 1e-9:
    return None
  return pips


def caps_from(setups: list[dict], q: dict) -> dict[str, dict[str, float]]:
  """Per pair the p80 of the structural stops seen in D, per model."""
  out: dict = {}
  for symbol in FX:
    for model in ("q75", "q90", "go"):
      values = [p for s in setups if s["world"] == "open" and s["symbol"] == symbol and s["split"] == "D" for p in [stop_pips(s, model, q, {})] if p is not None]
      if values:
        out.setdefault(symbol, {})[model] = float(np.quantile(values, 0.8))
  return out


def targets_for(tp: str, be: str) -> tuple[list[tuple[float, float]], int]:
  levels = list(TPS[tp])
  trigger, index = BES[be], -1
  if trigger is not None:
    same = [i for i, (r, _) in enumerate(levels) if abs(r - trigger) < 1e-9]
    if same:
      index = same[0]
    else:
      index = sum(1 for r, _ in levels if r < trigger)
      levels.insert(index, (trigger, 0.0))
  return levels, index


def build_spec(s: dict, pips: float, tp: str, be: str) -> tuple[M.Spec, int]:
  """The setup's own entry with the stop at ``pips`` from the reference entry and the targets at k x that distance. Returns the spec and the index of the first real target."""
  sign = 1 if s["direction"] == "BUY" else -1
  pip = PIP[s["symbol"]]
  levels, be_index = targets_for(tp, be)
  targets = [(s["ref"] + sign * r * pips * pip, ratio) for r, ratio in levels]
  first_real = next(i for i, (_, ratio) in enumerate(levels) if ratio > 0)
  spec = dataclasses.replace(s["spec0"], stop=s["ref"] - sign * pips * pip, targets=targets, be_index=be_index, trail=(10**9, 0))
  return spec, first_real


# ---------------------------------------------------------------------------------------------------------------------------------------- simulation

_WORK: dict = {}


def simulate_one(s: dict, sl: str, tp: str, be: str, q: dict, caps: dict, raw: list, times: list, commission: float):
  pips = stop_pips(s, sl, q, caps)
  if pips is None:
    return None
  spec, first_real = build_spec(s, pips, tp, be)
  result = M.simulate(spec, raw, _WORK["params"][s["symbol"]], times)
  if spec.kind == "single_limit" and result.filled and result.filled_at >= spec.expires:
    return None
  if not result.filled:
    return None
  actual = abs(result.entry - spec.stop) / PIP[s["symbol"]]
  net = result.r - (commission / actual if actual > 0 else 0.0)
  return net, result.targets_booked > first_real, result.entry, result.filled_at, pips


def work(index: int):
  s = _WORK["setups"][index]
  symbol = s["symbol"]
  M.TICK, M.PIP = TICK[symbol], PIP[symbol]
  raw, times = _WORK["bars"][symbol]
  out = {}
  if s["world"] == "master":  # today's real plan as the planner made it (its own stop and targets): one run, kept under the TODAY key
    spec = s["spec0"]
    result = M.simulate(spec, raw, _WORK["params"][symbol], times)
    if result.filled and not (spec.kind == "single_limit" and result.filled_at >= spec.expires):
      actual = abs(result.entry - spec.stop) / PIP[symbol]
      first_real = next(i for i, (_, ratio) in enumerate(spec.targets) if ratio > 0)
      out[COMBOS.index(TODAY)] = (result.r - _WORK["commission"][symbol] / actual, result.targets_booked > first_real, result.entry, result.filled_at, s["actual_pips"])
    return index, out
  for c, (sl, tp, be) in enumerate(COMBOS):
    one = simulate_one(s, sl, tp, be, _WORK["q"], _WORK["caps"], raw, times, _WORK["commission"][symbol])
    if one is not None:
      out[c] = one
  return index, out


def run_grid(setups: list[dict], bars: dict, q: dict, caps: dict, commission: dict, workers: int) -> list[dict]:
  _WORK.update(setups=setups, bars={sym: (b, [x[0] for x in b]) for sym, b in bars.items()}, q=q, caps=caps, commission=commission,
               params={sym: M.Params(spread=SPREAD[sym], delay=0, tp_first=False, risk_weight=0.333, risk_since=10**12) for sym in FX})
  results = [dict() for _ in setups]
  with mp.get_context("fork").Pool(workers) as pool:
    for index, out in pool.imap_unordered(work, range(len(setups)), chunksize=8):
      results[index] = out
  return results


# ---------------------------------------------------------------------------------------------------------------------------------------- statistics

def day_of(at: float) -> str:
  return dt.datetime.fromtimestamp(at, UTC).date().isoformat()


def trades_of(setups: list[dict], results: list[dict], symbol: str, combo: tuple[str, str, str], split: str | None, world: str = "open") -> list[dict]:
  c = COMBOS.index(combo)
  return [{"i": i, "r": results[i][c][0], "tp1": results[i][c][1], "at": s["at"], "day": day_of(s["at"]), "thesis": s["thesis"], "fill": results[i][c][2], "filled_at": results[i][c][3],
           "pips": results[i][c][4]}
          for i, s in enumerate(setups) if s["world"] == world and s["symbol"] == symbol and (split is None or s["split"] == split) and c in results[i]]


def today_trades(setups: list[dict], results: list[dict], symbol: str, split: str | None) -> list[dict]:
  """Today's configuration is what master's planner really planned (its own stop and targets), not the replica."""
  return trades_of(setups, results, symbol, TODAY, split, world="master")


def once_per_thesis(trades: list[dict]) -> list[dict]:
  seen, out = set(), []
  for t in sorted(trades, key=lambda x: x["at"]):
    if t["thesis"] not in seen:
      seen.add(t["thesis"])
      out.append(t)
  return out


def mean(trades: list[dict]) -> float | None:
  return float(np.mean([t["r"] for t in trades])) if trades else None


def day_arrays(trades: list[dict], days: list[str]) -> tuple[np.ndarray, np.ndarray]:
  index = {d: i for i, d in enumerate(days)}
  total, count = np.zeros(len(days)), np.zeros(len(days))
  for t in trades:
    total[index[t["day"]]] += t["r"]
    count[index[t["day"]]] += 1
  return total, count


def interval(trades: list[dict], draws: int = 4000, seed: int = 1) -> tuple[float, float] | None:
  days = sorted({t["day"] for t in trades})
  if len(days) < 2:
    return None
  total, count = day_arrays(trades, days)
  pick = np.random.default_rng(seed).integers(0, len(days), (draws, len(days)))
  means = total[pick].sum(1) / np.maximum(count[pick].sum(1), 1)
  return float(np.quantile(means, 0.05)), float(np.quantile(means, 0.95))


def difference(mine: list[dict], rest: list[dict], draws: int = 4000, seed: int = 1) -> tuple[float | None, tuple[float, float] | None]:
  """mean(mine) - mean(rest), and the 90% interval of it resampling the same days for both."""
  if not mine or not rest:
    return None, None
  days = sorted({t["day"] for t in mine} | {t["day"] for t in rest})
  point = mean(mine) - mean(rest)
  if len(days) < 2:
    return point, None
  (sa, ca), (sb, cb) = day_arrays(mine, days), day_arrays(rest, days)
  pick = np.random.default_rng(seed).integers(0, len(days), (draws, len(days)))
  na, nb = ca[pick].sum(1), cb[pick].sum(1)
  ok = (na > 0) & (nb > 0)
  diffs = sa[pick].sum(1)[ok] / na[ok] - sb[pick].sum(1)[ok] / nb[ok]
  return point, (float(np.quantile(diffs, 0.05)), float(np.quantile(diffs, 0.95))) if len(diffs) else None


def fmt(value: float | None, digits: int = 3, sign: bool = True) -> str:
  return "–" if value is None else format(value, f"{'+' if sign else ''}.{digits}f")


def fmt_ci(ci) -> str:
  return "–" if ci is None else f"[{ci[0]:+.3f}, {ci[1]:+.3f}]"


def stats(trades: list[dict]) -> dict:
  if not trades:
    return {"n": 0, "mean": None, "sum": 0.0, "win": None, "tp1": None}
  return {"n": len(trades), "mean": mean(trades), "sum": float(sum(t["r"] for t in trades)), "win": float(np.mean([t["r"] > 0 for t in trades])), "tp1": float(np.mean([t["tp1"] for t in trades]))}


# ---------------------------------------------------------------------------------------------------------------------------------------- the rule

def joined_difference(setups: list[dict], results: list[dict], live_ids: list[int], candidate: tuple) -> tuple[int, float | None]:
  """B: each live trade's setup replayed under the candidate (open world) and as today's real plan (master world); a configuration that does not trade it earns 0 on it.
  ``live_ids`` are indices of open-world setups; the master-world twin is found by opportunity id. Returns (n, mean candidate - today)."""
  a, b = COMBOS.index(candidate), COMBOS.index(TODAY)
  twin = {(s["id"]): i for i, s in enumerate(setups) if s["world"] == "master"}
  diffs = []
  for i in live_ids:
    j = twin.get(setups[i]["id"])
    if j is None:
      continue
    diffs.append((results[i][a][0] if a in results[i] else 0.0) - (results[j][b][0] if b in results[j] else 0.0))
  return len(diffs), (float(np.mean(diffs)) if diffs else None)


def pick_candidate(setups: list[dict], results: list[dict], symbol: str) -> tuple[tuple | None, list[tuple]]:
  """The combination with the best mean net R in D among those with at least MIN_D trades there, and the ranking of the top three."""
  rows = []
  for combo in COMBOS:
    if combo[0] not in RULE_SLS:
      continue
    d = trades_of(setups, results, symbol, combo, "D")
    if len(d) >= MIN_D:
      rows.append((mean(d), combo, d))
  rows.sort(key=lambda x: -x[0])
  return (rows[0][1] if rows else None), [(r[1], r[0], len(r[2])) for r in rows[:3]]


def apply_rule(setups: list[dict], results: list[dict], symbol: str, live: list[int]) -> dict:
  candidate, top = pick_candidate(setups, results, symbol)
  out = {"symbol": symbol, "candidate": candidate, "top3": top, "conditions": {}, "ships": False}
  today_a = today_trades(setups, results, symbol, "A")
  out["today"] = {"D": stats(today_trades(setups, results, symbol, "D")), "A": stats(today_a)}
  if candidate is None:
    out["verdict"] = "no combination has 60 labelled trades in D"
    return out
  cand_d, cand_a = trades_of(setups, results, symbol, candidate, "D"), trades_of(setups, results, symbol, candidate, "A")
  out["cand"] = {"D": stats(cand_d), "A": stats(cand_a)}
  replica_a = trades_of(setups, results, symbol, TODAY, "A")  # today's band replayed in the same world as the candidate (sensitivity)
  if candidate == TODAY:
    out["verdict"] = "the band replica of today's configuration is the best in D: nothing to change"
    out["conditions"] = {"1": True}
    return out
  delta, ci = difference(cand_a, today_a)
  once_c, once_t = once_per_thesis(cand_a), once_per_thesis(today_a)
  delta_once, ci_once = difference(once_c, once_t)
  b_n, b_delta = joined_difference(setups, results, live, candidate)
  c1 = len(cand_d) >= MIN_D and len(cand_a) >= MIN_A
  c2 = delta is not None and delta > 0 and ci is not None and ci[0] > LOWER_BOUND
  c3 = b_delta is not None and b_delta > 0 and b_n > 0
  c4 = delta_once is not None and delta_once > 0
  c5 = sum(t["r"] for t in cand_a) >= sum(t["r"] for t in today_a)
  out["conditions"] = {"1": c1, "2": c2, "3": c3, "4": c4, "5": c5}
  delta_replica, ci_replica = difference(cand_a, replica_a)
  out.update(delta_replica=delta_replica, ci_replica=ci_replica, delta_a=delta, ci_a=ci, delta_once=delta_once, ci_once=ci_once, b_n=b_n, b_delta=b_delta, b_thin=b_n < MIN_B, sum_a=(sum(t["r"] for t in cand_a), sum(t["r"] for t in today_a)))
  out["ships"] = all((c1, c2, c3, c4, c5))
  failed = [k for k, v in out["conditions"].items() if not v]
  out["verdict"] = ("SHIPS" + (" (live thin: sign only)" if out["b_thin"] else "")) if out["ships"] else "stays as is: condition " + ", ".join(failed) + " fails"
  return out


# ---------------------------------------------------------------------------------------------------------------------------------------- report

def combo_name(combo: tuple) -> str:
  return f"{combo[0]} / {combo[1]} / BE {combo[2]}"


def a2_share(setups: list[dict], q: dict) -> str:
  rows = []
  for symbol in FX:
    lo, hi, _ = BAND[symbol]
    for frame in ("M5", "M15", "H1"):
      subset = [s for s in setups if s["world"] == "open" and s["symbol"] == symbol and s["frame"] == frame]
      if not subset:
        continue
      cells = []
      for model in ("q75", "q90"):
        pips = [structural_pips(s, model, q) for s in subset]
        pips = [p for p in pips if p is not None]
        if not pips:
          cells += ["–"]
          continue
        below, above = sum(p < lo for p in pips), sum(p > hi for p in pips)
        cells.append(f"{below / len(pips):.0%} / {1 - (below + above) / len(pips):.0%} / {above / len(pips):.0%}, median {np.median(pips):.1f}")
      tech = [s["tech"] for s in subset]
      refused = sum(band_pips(s) is None for s in subset)
      rows.append([symbol, frame, len(subset), f"{lo:g}-{hi:g}", f"{np.mean([t < lo for t in tech]):.0%} below the floor, median {np.median(tech):.1f}", cells[0], cells[1], f"{refused / len(subset):.0%}"])
  head = ["pair", "frame", "setups", "band pips", "Go's technical stop", "structural q75: below / inside / above band", "structural q90: below / inside / above band", "refused by today's band"]
  return "\n".join(["### A2b. Where the structural stop falls against today's band", "", base.table(head, rows), ""])


def excursions(setups: list[dict], results: list[dict], bars: dict, symbol: str) -> str:
  """MFE / MAE of the unstopped price over 4 / 8 / 24 hours after today's fill, in R of today's stop."""
  c = COMBOS.index(TODAY)
  raw, times = bars[symbol]
  hi, lo = np.array([b[2] for b in raw]), np.array([b[3] for b in raw])
  pip, spread = PIP[symbol], SPREAD[symbol]
  by_frame: dict = collections.defaultdict(lambda: {h: ([], []) for h in HORIZONS})
  for i, s in enumerate(setups):
    if s["world"] != "master" or s["symbol"] != symbol or s["split"] != "D" or c not in results[i]:
      continue
    _, _, fill, filled_at, pips = results[i][c]
    sign = 1 if s["direction"] == "BUY" else -1
    start = bisect.bisect_left(times, filled_at - filled_at % 60)
    for h in HORIZONS:
      stop = bisect.bisect_left(times, filled_at + h * 3600)
      if stop - start < h * 30:  # no bars for most of the horizon
        continue
      if sign > 0:
        mfe, mae = hi[start:stop].max() - fill, fill - lo[start:stop].min()
      else:
        mfe, mae = fill - (lo[start:stop].min() + spread), (hi[start:stop].max() + spread) - fill
      by_frame[s["frame"]][h][0].append(max(mfe, 0.0) / pip / pips)
      by_frame[s["frame"]][h][1].append(max(mae, 0.0) / pip / pips)
  rows = []
  for frame in ("M5", "M15", "H1"):
    for h in HORIZONS:
      mfe, mae = by_frame[frame][h] if frame in by_frame else ([], [])
      if len(mfe) >= 10:
        rows.append([symbol, frame, f"{h} h", len(mfe), f"{np.median(mfe):.2f}", f"{np.quantile(mfe, 0.75):.2f}", f"{np.mean(np.array(mfe) >= 1):.0%}", f"{np.mean(np.array(mfe) >= 2):.0%}",
                     f"{np.median(mae):.2f}", f"{np.quantile(mae, 0.75):.2f}", f"{np.mean(np.array(mae) >= 1):.0%}"])
  return base.table(["pair", "frame", "horizon", "n", "MFE median R", "MFE q75", "MFE >= 1R", "MFE >= 2R", "MAE median R", "MAE q75", "MAE >= 1R"], rows) if rows else ""


def grid_table(setups: list[dict], results: list[dict], symbol: str, rule: dict) -> str:
  rows = []
  for rank, (combo, d_mean, n_d) in enumerate(rule["top3"], 1):
    a = stats(trades_of(setups, results, symbol, combo, "A"))
    d = stats(trades_of(setups, results, symbol, combo, "D"))
    rows.append([rank, combo_name(combo), d["n"], fmt(d["mean"]), f"{d['win']:.0%}", f"{d['tp1']:.0%}", a["n"], fmt(a["mean"]), f"{a['win']:.0%}" if a["n"] else "–", f"{a['tp1']:.0%}" if a["n"] else "–"])
  today = [stats(today_trades(setups, results, symbol, s)) for s in ("D", "A")]
  rows.append(["today", combo_name(TODAY), today[0]["n"], fmt(today[0]["mean"]), f"{today[0]['win']:.0%}" if today[0]["n"] else "–", f"{today[0]['tp1']:.0%}" if today[0]["n"] else "–", today[1]["n"],
               fmt(today[1]["mean"]), f"{today[1]['win']:.0%}" if today[1]["n"] else "–", f"{today[1]['tp1']:.0%}" if today[1]["n"] else "–"])
  for model in ("go", "go+cap"):  # reported, not eligible: what the stop envelope alone (a tiny min, a cap) could do with Go's own technical stop
    cands = [(mean(trades_of(setups, results, symbol, c, "D")), c) for c in COMBOS if c[0] == model and len(trades_of(setups, results, symbol, c, "D")) >= MIN_D]
    if cands:
      combo = max(cands, key=lambda x: x[0])[1]
      d, a = stats(trades_of(setups, results, symbol, combo, "D")), stats(trades_of(setups, results, symbol, combo, "A"))
      rows.append(["info", combo_name(combo), d["n"], fmt(d["mean"]), f"{d['win']:.0%}", f"{d['tp1']:.0%}", a["n"], fmt(a["mean"]), f"{a['win']:.0%}" if a["n"] else "–", f"{a['tp1']:.0%}" if a["n"] else "–"])
  return base.table(["rank in D", "configuration", "D n", "D mean net R", "D win", "D TP1 hit", "A n", "A mean net R", "A win", "A TP1 hit"], rows)


def by_component(setups: list[dict], results: list[dict], symbol: str) -> str:
  """Mean net R in D by one component at a time (the best of the others kept free): how much each choice matters."""
  def best(filter_fn):
    values = [mean(trades_of(setups, results, symbol, c, "D")) for c in COMBOS if filter_fn(c) and len(trades_of(setups, results, symbol, c, "D")) >= MIN_D]
    return max((v for v in values if v is not None), default=None)
  rows = [["stop model " + sl, fmt(best(lambda c, sl=sl: c[0] == sl))] for sl in SLS] + [["targets " + tp, fmt(best(lambda c, tp=tp: c[1] == tp))] for tp in TPS] \
         + [["break-even " + be, fmt(best(lambda c, be=be: c[2] == be))] for be in BES]
  return base.table(["component", "best mean net R in D with that component"], rows)


def depth_table(setups: list[dict], results: list[dict], symbol: str) -> str:
  c = COMBOS.index(TODAY)
  buckets: dict = collections.defaultdict(list)
  for i, s in enumerate(setups):
    if s["world"] != "master" or s["symbol"] != symbol or c not in results[i] or s["zone"] is None:
      continue
    low, high = min(s["zone"]), max(s["zone"])
    if high - low < PIP[symbol] * 0.5:
      continue
    fill = results[i][c][2]
    depth = (high - fill) / (high - low) if s["direction"] == "BUY" else (fill - low) / (high - low)
    third = "shallow" if depth < 1 / 3 else "middle" if depth < 2 / 3 else "deep"
    buckets[(s["split"], third)].append({"r": results[i][c][0], "tp1": results[i][c][1], "day": day_of(s["at"]), "thesis": s["thesis"], "at": s["at"]})
  rows = []
  for split in ("D", "A"):
    for third in ("shallow", "middle", "deep"):
      t = buckets.get((split, third), [])
      rows.append([symbol, split, third, len(t), fmt(mean(t)), fmt_ci(interval(t)) if len(t) >= 10 else "–", f"{np.mean([x['tp1'] for x in t]):.0%}" if t else "–"])
  return base.table(["pair", "split", "fill depth", "n", "mean net R", "90% CI", "TP1 hit"], rows)


def session_table(setups: list[dict], results: list[dict], symbol: str, live: list[dict]) -> tuple[str, dict]:
  c = COMBOS.index(TODAY)
  groups: dict = collections.defaultdict(list)
  for i, s in enumerate(setups):
    if s["world"] == "master" and s["symbol"] == symbol and c in results[i]:
      groups[(s["split"], base.session_of_hour(base.hour_of(s["at"])))].append({"r": results[i][c][0], "day": day_of(s["at"]), "thesis": s["thesis"], "at": s["at"]})
  for t in live:
    if t["symbol"] == symbol:
      groups[("B", base.session_of_hour(base.hour_of(t["at"])))].append({"r": t["r"], "day": t["day"], "thesis": t["thesis"], "at": t["at"]})
  rows = []
  for session in SESSION_ORDER:
    cells = []
    for split in ("D", "A", "B"):
      t = groups.get((split, session), [])
      cells += [len(t), fmt(mean(t))]
    rows.append([symbol, session] + cells)
  return base.table(["pair", "session (UTC)", "D n", "D mean R", "A n", "A mean R", "B n", "B live R"], rows), groups


def hour_table(setups: list[dict], results: list[dict], symbol: str, live: list[dict]) -> str:
  c = COMBOS.index(TODAY)
  cells: dict = collections.defaultdict(list)
  for i, s in enumerate(setups):
    if s["world"] == "master" and s["symbol"] == symbol and c in results[i]:
      cells[(s["split"], base.hour_of(s["at"]))].append(results[i][c][0])
  for t in live:
    if t["symbol"] == symbol:
      cells[("B", base.hour_of(t["at"]))].append(t["r"])
  rows = [[symbol, f"{h:02d}"] + [x for split in ("D", "A", "B") for x in (len(cells.get((split, h), [])), fmt(float(np.mean(cells[(split, h)])) if cells.get((split, h)) else None, 2))] for h in range(24)]
  return base.table(["pair", "hour UTC", "D n", "D R", "A n", "A R", "B n", "B R"], rows)


def session_verdicts(groups: dict[str, dict]) -> list[str]:
  """S1: the GBP pairs earn most in London and the overlap. S2: the JPY pairs are no worse in Asia than in London. S3: EURUSD / GBPUSD are worst in Asia."""
  out = []
  for name, pairs in (("S1 GBP pairs best in London and the overlap", ("GBPUSD", "GBPJPY")), ("S2 JPY pairs no worse in Asia than in London", ("USDJPY", "GBPJPY")),
                      ("S3 EURUSD / GBPUSD worst in Asia", ("EURUSD", "GBPUSD"))):
    for symbol in pairs:
      g = groups[symbol]
      parts = []
      for split in ("D", "A"):
        def trades(sessions, split=split):
          return [t for s in sessions for t in g.get((split, s), [])]
        if name.startswith("S1"):
          inside, outside = trades(("london", "overlap")), trades(("asia", "ny", "late"))
          point, ci = difference(inside, outside)
          ok = point is not None and point > 0
          parts.append(f"{split}: London+overlap {fmt(mean(inside))} (n {len(inside)}) vs the rest {fmt(mean(outside))} (n {len(outside)}), difference {fmt(point)} {fmt_ci(ci)} -> {'holds' if ok else 'does not hold'}")
        elif name.startswith("S2"):
          asia, london = trades(("asia",)), trades(("london",))
          point, ci = difference(asia, london)
          ok = point is not None and ci is not None and ci[0] > LOWER_BOUND
          parts.append(f"{split}: Asia {fmt(mean(asia))} (n {len(asia)}) vs London {fmt(mean(london))} (n {len(london)}), difference {fmt(point)} {fmt_ci(ci)} -> {'holds' if ok else 'does not hold'}")
        else:
          means = {s: mean(g.get((split, s), [])) for s in SESSION_ORDER if g.get((split, s))}
          worst = min(means, key=lambda k: means[k]) if means else None
          parts.append(f"{split}: worst session {worst} ({fmt(means.get(worst))}); Asia {fmt(means.get('asia'))} -> {'holds' if worst == 'asia' else 'does not hold'}")
      out.append(f"- **{name}, {symbol}**: " + "; ".join(parts))
  return out


def verdict_table(rules: dict[str, dict]) -> str:
  rows = []
  for symbol in FX:
    r = rules[symbol]
    cond = r.get("conditions") or {}
    rows.append([symbol, combo_name(r["candidate"]) if r.get("candidate") else "–", " ".join(f"{k}{'✓' if v else '✗'}" for k, v in cond.items()), fmt(r.get("delta_a")), fmt_ci(r.get("ci_a")),
                 fmt(r.get("delta_once")), f"{r.get('b_n', 0)} / {fmt(r.get('b_delta'))}", r["verdict"]])
  return base.table(["pair", "best in D", "conditions", "A ΔR vs today", "A 90% CI", "once per thesis ΔR", "B n / ΔR", "verdict"], rows)


# ---------------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  assert len(COMBOS) == 105 and TODAY in COMBOS
  assert targets_for("1R+2R", "1R") == ([(1.0, 0.5), (2.0, 0.5)], 0)
  assert targets_for("2.0R", "1.5R") == ([(1.5, 0.0), (2.0, 1.0)], 0)
  assert targets_for("1/2/3R", "1.5R") == ([(1.0, 0.4), (1.5, 0.0), (2.0, 0.3), (3.0, 0.3)], 1)
  assert targets_for("1R+2R", "none") == ([(1.0, 0.5), (2.0, 0.5)], -1)
  # a BUY at 1.1000 with a 12 pip stop: stop 1.0988, targets 1.1012 / 1.1024; the band keeps a 5 pip technical stop at its 12 pip floor and refuses 25 pips
  M.TICK, M.PIP = 0.00001, 0.0001
  spec0 = M.Spec(direction="BUY", at=0, expires=10**9, kind="single_limit", legs=[("L1", 1.1, 1.0, None)], stop=1.0995, targets=[(1.1005, 0.5), (1.101, 0.5)], order_price=1.1, be_buffer=0.00006)
  s = {"symbol": "EURUSD", "direction": "BUY", "spec0": spec0, "ref": 1.1, "tech": 5.0, "edge": 1.0996, "frame": "M5"}
  assert band_pips(s) == 12.0 and band_pips({**s, "tech": 25.0}) is None and band_pips({**s, "tech": 19.0}) == 19.0
  jpy = {**s, "symbol": "USDJPY", "tech": 9.0}
  # the JPY floor widens 9 pips to 18 (2.0x, allowed) and 8 pips to 18 (2.25x, refused)
  assert band_pips({**jpy, "tech": 9.0}) == 18.0 and band_pips({**jpy, "tech": 8.0}) is None
  q = {"EURUSD": {"M5": {"q75": 2.0, "q90": 4.0}}}
  assert abs(structural_pips(s, "q75", q) - 6.0) < 1e-9 and abs(structural_pips(s, "q90", q) - 8.0) < 1e-9
  assert structural_pips({**s, "edge": 1.0999}, "q75", {"EURUSD": {"M5": {"q75": 0.5, "q90": 1.0}}}) is None  # 1.5 pips < the 2 pip floor
  spec, first = build_spec(s, 12.0, "1R+2R", "1R")
  assert abs(spec.stop - 1.0988) < 1e-9 and abs(spec.targets[0][0] - 1.1012) < 1e-9 and abs(spec.targets[1][0] - 1.1024) < 1e-9 and spec.be_index == 0 and first == 0
  # one bar run: the price goes to +1R, back through the break-even, and the rest is stopped there; then the same under a 2.0R single target with a 1R break-even trigger
  bars = [[0, 1.1, 1.1001, 1.0999, 1.1, 0], [60, 1.1, 1.1014, 1.0999, 1.1013, 0], [120, 1.1013, 1.1014, 1.0990, 1.1, 0], [180, 1.1, 1.1, 1.098, 1.098, 0]]
  params = M.Params(spread=0.0, delay=0, tp_first=False, risk_weight=0.333, risk_since=10**12)
  result = M.simulate(spec, bars, params, [b[0] for b in bars])
  assert result.filled and result.targets_booked == 1 and result.r > 0, result
  spec2, first2 = build_spec(s, 12.0, "2.0R", "1R")
  assert first2 == 1 and spec2.be_index == 0 and spec2.targets[0][1] == 0.0
  result2 = M.simulate(spec2, bars, params, [b[0] for b in bars])
  assert result2.filled and abs(result2.r) < 0.1 and result2.targets_booked == 1  # break-even after the 1R trigger: stopped near zero, the trigger is not a booked take-profit... counted as index 0
  # statistics
  a = [{"r": 0.3, "day": f"2026-01-{d:02d}", "thesis": f"t{d}", "at": d} for d in range(1, 21)]
  b = [{"r": 0.0, "day": f"2026-01-{d:02d}", "thesis": f"t{d}", "at": d} for d in range(1, 21)]
  point, ci = difference(a, b)
  assert abs(point - 0.3) < 1e-9 and ci[0] > 0.29
  assert len(once_per_thesis(a + a)) == 20
  print("selftest ok")


def load_captures(items: list[str]) -> dict[str, dict]:
  return {item.split("=", 1)[0]: base.load_capture(item.split("=", 1)[1]) for item in items}


def split_items(items: list[str]) -> dict[str, list[str]]:
  out: dict[str, list[str]] = collections.defaultdict(list)
  for item in items:
    symbol, pattern = item.split("=", 1)
    out[symbol].append(pattern)
  return out


def replica_check(setups: list[dict], results: list[dict]) -> tuple[str, dict]:
  """Today's band replayed on the open-band world against the plans master really produced for the same opportunities (A). They differ by arbitration only: the open world
  plans the setups the band refuses, and those take thesis and zone claims master's world leaves to others (the JPY pairs). So today's configuration is master's own plans."""
  rows, summary = [], {}
  for symbol in FX:
    real = [s for s in setups if s["world"] == "master" and s["symbol"] == symbol and s["split"] == "A"]
    open_ids = {s["id"]: s for s in setups if s["world"] == "open" and s["symbol"] == symbol}
    same = differs = absent = 0
    for s in real:
      o = open_ids.get(s["id"])
      if o is None:
        absent += 1
        continue
      mine = band_pips(o)
      same += mine is not None and abs(mine - s["actual_pips"]) < 0.15
      differs += mine is None or abs(mine - s["actual_pips"]) >= 0.15
    replica, mine_real = trades_of(setups, results, symbol, TODAY, "A"), today_trades(setups, results, symbol, "A")
    master_ids = {s["id"] for s in real}
    extra = sum(1 for t in replica if setups[t["i"]]["id"] not in master_ids)
    rows.append([symbol, len(real), same, differs, absent, len(mine_real), fmt(mean(mine_real)), len(replica), extra, fmt(mean(replica))])
    summary[symbol] = {"master_plans": len(real), "same_stop": same, "absent_in_open": absent, "master_trades": len(mine_real), "master_mean": mean(mine_real), "replica_trades": len(replica), "replica_mean": mean(replica)}
  return base.table(["pair", "master plans (A)", "band replica: same stop", "differs / refused", "no open plan (arbitration)", "master trades", "master mean net R", "replica trades", "of them not a master plan", "replica mean net R"], rows), summary


def live_setups(args, captures: dict[str, dict], setups: list[dict]) -> tuple[list[dict], dict[str, list[int]], dict]:
  """The broker-settled FX trades of B, with their setup's index in ``setups`` where the open plan has it."""
  import sel1_setup_selection as sel1
  raw = {item.split("=", 1)[0]: json.loads(Path(item.split("=", 1)[1]).read_text()) for item in args.capture}  # label_live reads the capture's own ``timeframes``
  live, counts, _ = sel1.label_live(args.deals, args.books, None, raw, {})
  index = {s["id"]: i for i, s in enumerate(setups) if s["world"] == "open"}
  # The live engine and the replay do not always give the same setup the same id (ids hash the engine's state), so a live trade is also matched to the replayed setup
  # of the same strategy, direction, creation time and entry zone (to one pip).
  by_key: dict[tuple, list[int]] = collections.defaultdict(list)
  for i, s in enumerate(setups):
    if s["world"] == "open":
      by_key[(s["symbol"], s["key"][0], s["key"][1], s["key"][2])].append(i)
  by_id = collections.Counter()
  joined: dict[str, list[int]] = {symbol: [] for symbol in FX}
  rows, unjoined = [], collections.Counter()
  for t in live:
    if t["symbol"] not in FX:
      continue
    i = index.get(t["id"])
    by_id[t["symbol"]] += i is not None
    if i is None:
      payload = t["payload"]
      tolerance = 1e-4 if t["symbol"] in ("EURUSD", "GBPUSD") else 1e-2
      for j in by_key.get((t["symbol"], payload["strategy"], payload["direction"], int(payload.get("created_at") or 0)), []):
        key = setups[j]["key"]
        if abs(key[3] - payload["entry"]["low"]) <= tolerance and abs(key[4] - payload["entry"]["high"]) <= tolerance:
          i = j
          break
    row = {"symbol": t["symbol"], "at": t["at"], "r": t["r"], "day": t["day"], "thesis": t["thesis"], "id": t["id"]}
    rows.append(row)
    if i is None:
      unjoined[t["symbol"]] += 1
    else:
      joined[t["symbol"]].append(i)
  return rows, joined, {"broker": counts, "fx_trades": len(rows), "joined_by_id": dict(by_id), "joined_by_setup_key": {k: len(v) - by_id[k] for k, v in joined.items()}, "no_open_plan": dict(unjoined)}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture", action="append", default=[], help="SYMBOL=path of the bars capture (Dec 2025 - Dec 2026)")
  parser.add_argument("--envelopes", action="append", default=[], help="SYMBOL=glob of the Go replay envelopes (repeatable)")
  parser.add_argument("--plans", action="append", default=[], help="SYMBOL=glob of the open-band plan rows (repeatable)")
  parser.add_argument("--master", action="append", default=[], help="SYMBOL=glob of the plan rows master's own planner produces (today's configuration), D and A")
  parser.add_argument("--deals", required=False)
  parser.add_argument("--books")
  parser.add_argument("--events", help="ts_utc|currency lines of the calendar")
  parser.add_argument("--workers", type=int, default=12)
  parser.add_argument("--out", default="fxt1_grid.md")
  parser.add_argument("--json", default="fxt1_grid.json")
  parser.add_argument("--cache", help="pickle of the grid results (reused when it exists)")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  import pickle
  captures = load_captures(args.capture)
  bars = {symbol: (captures[symbol]["M1"], [b[0] for b in captures[symbol]["M1"]]) for symbol in FX}
  deals = json.loads(Path(args.deals).read_text())
  costs = base.costs(deals)
  commission = {symbol: costs[symbol]["commission_pips"] for symbol in FX}
  env, plans, master = split_items(args.envelopes), split_items(args.plans), split_items(args.master)
  setups = [s for symbol in FX for s in load_setups(symbol, env[symbol], plans[symbol])]
  setups += [s for symbol in FX for s in load_setups(symbol, env[symbol], master[symbol], world="master")]
  q = base.noise_quantiles(captures, until=A_START)
  caps = caps_from(setups, q)
  if args.cache and Path(args.cache).exists():
    results = pickle.loads(Path(args.cache).read_bytes())
  else:
    results = run_grid(setups, {symbol: bars[symbol][0] for symbol in FX}, q, caps, commission, args.workers)
    if args.cache:
      Path(args.cache).write_bytes(pickle.dumps(results))
  live, joined, live_counts = live_setups(args, captures, setups)
  rules = {symbol: apply_rule(setups, results, symbol, joined[symbol]) for symbol in FX}
  check_table, check = replica_check(setups, results)

  medians = {"today's stop": {}, "q90 structural": {}}
  for symbol in FX:
    for frame in ("M5", "M15", "H1"):
      sub = [s for s in setups if s["world"] == "open" and s["symbol"] == symbol and s["frame"] == frame]
      today = [p for p in (band_pips(s) for s in sub) if p is not None]
      struct = [p for p in (structural_pips(s, "q90", q) for s in sub) if p is not None]
      if today:
        medians["today's stop"].setdefault(symbol, {})[frame] = float(np.median(today))
      if struct:
        medians["q90 structural"].setdefault(symbol, {})[frame] = float(np.median(struct))
  out = ["# PR-FXT1 Part A", "", "## Method and caveats", "",
         f"Setups: {sum(s['world'] == 'open' for s in setups)} published FX setups planned with the stop band open (D {sum(s['split'] == 'D' and s['world'] == 'open' for s in setups)}, A {sum(s['split'] == 'A' and s['world'] == 'open' for s in setups)}), "
         f"and {sum(s['world'] == 'master' for s in setups)} plans master itself produces (today's configuration). Grid: {len(COMBOS)} configurations per setup. "
         f"Held-penetration quantiles and the p80 caps are cut on D only. Commission pips per round trip: " + ", ".join(f"{k} {v:.2f}" for k, v in commission.items()) + ".", "",
         "Today's band replayed on the open-band world against the plans master produces (window A):", "", check_table, "",
         f"Live trades of B: {live_counts}", ""]
  out += [base.a1(captures), base.news_effect(captures, base.load_events(args.events) if args.events else []), base.a2_noise(captures), a2_share(setups, q)]
  full = base.a3(deals, medians["today's stop"])
  structural = base.a3(deals, medians["q90 structural"])
  full = full.replace("Cost at the median structural stop of each pair x structure frame", "Cost at the median of today's stop of each pair x structure frame (the band's minimum, mostly)")
  out += [full, "With the structural q90 stop of each pair x frame instead of today's:", "", structural[structural.index("Cost at the median"):], ""]
  out += ["## A4. Exits", ""]
  for symbol in FX:
    out += [f"### {symbol}", "", "MFE / MAE of the unstopped price after today's fill, in R of today's stop (D):", "", excursions(setups, results, {s: bars[s] for s in FX}, symbol), "",
            "Expectancy grid, net of commission, top three in D and today's configuration:", "", grid_table(setups, results, symbol, rules[symbol]), "",
            "Best mean net R in D by component:", "", by_component(setups, results, symbol), ""]
  out += ["## A5. Entry depth", "", "FX plan rows with more than one entry leg: " + str(sum(s["legs"] > 1 for s in setups)) + f" of {len(setups)} (`entry_clips: 2` splits scalp and ladder entries; an FX entry is one order).", ""]
  out += [depth_table(setups, results, symbol) + "\n" for symbol in FX]
  out += ["## A6. When to trade", ""]
  groups = {}
  for symbol in FX:
    table_text, groups[symbol] = session_table(setups, results, symbol, live)
    out += [table_text, ""]
  out += ["Verdicts:", ""] + session_verdicts(groups) + ["", "Hours (UTC) per pair:", ""]
  out += [hour_table(setups, results, symbol, live) + "\n" for symbol in FX]
  out += ["## The rule", "", verdict_table(rules), ""]
  Path(args.out).write_text("\n".join(out).replace("\\n", "\n"), encoding="utf-8")
  Path(args.json).write_text(json.dumps({"rules": rules, "check": check, "live": live_counts, "q": q, "caps": caps, "commission": commission}, indent=1, default=str))
  print(verdict_table(rules))


if __name__ == "__main__":
  main()
