"""PR-Q2: the confirmed entry, per strategy and symbol (``execution.confirmed_entry``).

    confirmed_entry:
      <strategy_id>:
        <SYMBOL>: v0 | v2

``v0`` (also: not listed) trades as before: the published entry is filled on a touch. ``v2`` enters only on a lower-timeframe change of character out of the tapped band.

The CHoCH entry (BUY; SELL mirrors):

* tap: the first closed bar of the setup's structure frame that trades into the published entry band, closing between the confirmation and the end of the reaction
  window (``reaction_freshness.max_minutes``); none in the window is ``expired_no_tap``;
* from the tap, a lower-timeframe bar (M1 for M5/M15 setups, M5 for H1) that CLOSES above the latest swing high (pivot 2/2) formed since the tap, body >= 0.6 of its range;
* R_L, the lowest lower-timeframe low from the tap to that bar, must lie inside the band (a level strategy: not beyond its published invalidation);
* S_ltf = R_L minus the lower timeframe's noise buffer. One market order when the fill is within the symbol's stop of S_ltf, else ``choch_reaction_too_wide``.
  An instrument with a fixed stop (XAU) uses it; any other uses its stop envelope: the stop is at S_ltf, at least the envelope's minimum, at most its maximum;
* a lower-timeframe close beyond the published invalidation first is ``setup_failed``; no CHoCH within 60 minutes of the tap bar's close is ``expired_no_ltf_choch``.

Closed bars only.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# Imported by app.core.config to validate the section at load time: nothing from app at module level.
log = logging.getLogger(__name__)

V0, V2 = "v0", "v2"
VARIANTS = (V0, V2)
CHOCH_VARIANTS = frozenset({V2})
# Standard (non-scalp) strategies. The scalp lane, Trendline v2 (its own M1 contract), the HTF swing plan and Manual /algo are never routed here.
STRATEGIES = frozenset({
  "key_level", "confluence_zone", "supply", "demand", "order_block", "fvg", "ifvg", "crt", "flip_zone", "break_retest", "round_number", "asia_range", "shock_retest",
})
LEVEL_STRATEGIES = frozenset({"key_level", "break_retest", "round_number", "asia_range", "shock_retest"})

WAITING = "waiting"
ENTERED = "entered"
OUTSIDE_SETUP = "reaction_outside_setup"
TOO_WIDE = "choch_reaction_too_wide"
SETUP_FAILED = "setup_failed"
EXPIRED_NO_CHOCH = "expired_no_ltf_choch"
EXPIRED_NO_TAP = "expired_no_tap"
TERMINAL_OUTCOMES = frozenset({OUTSIDE_SETUP, TOO_WIDE, SETUP_FAILED, EXPIRED_NO_CHOCH, EXPIRED_NO_TAP})
EXPIRY_OUTCOMES = frozenset({EXPIRED_NO_CHOCH, EXPIRED_NO_TAP})
WAITING_REASON = "waiting_ltf_choch"
METRIC = "confirmed_entry"
WAIT_METRIC = "entry_wait_seconds"
CONFIRMATION_SOURCE_PREFIX = "ltf_choch_"
GUARD_MIN_TRADES = 20
GUARD_MIN_SECONDS = 21 * 86400
GUARD_SINCE_KEY = "auto_trade:confirmed_entry:since"

PIVOT_BARS = 2
MIN_BODY_FRACTION = 0.6
EXPIRY_SECONDS = 3600
LTF_FOR = {"M5": "M1", "M15": "M1", "H1": "M5"}
BUFFER_SPREAD_MULTIPLE = 1.0
NOISE_KEYS = ("invalidation_buffer_atr", "stop_buffer_atr")

_BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
# Bars read before the tap, for the ATR and the pivot's left side. A count, not a time span, so a market gap does not starve them.
_WARMUP_BARS = 30


class ConfirmedEntryConfigError(ValueError):
  """``execution.confirmed_entry`` holds an unknown strategy or variant, or an instrument lacks what the CHoCH entry needs."""


def _mapping(section: Any, name: str) -> Mapping[str, Any]:
  if isinstance(section, Mapping):
    return section
  if callable(getattr(section, "items", None)):  # a ConfigNode
    return dict(section.items())
  raise ConfirmedEntryConfigError(f"{name} must be a mapping, got {section!r}")


def parse_confirmed_entry(section: Any) -> dict[str, dict[str, str]]:
  """Fail-closed parse: an absent section routes nothing; anything present must be exactly right."""
  if section is None:
    return {}
  out: dict[str, dict[str, str]] = {}
  for strategy_id, row in _mapping(section, "execution.confirmed_entry").items():
    if strategy_id not in STRATEGIES:
      raise ConfirmedEntryConfigError(f"execution.confirmed_entry: {strategy_id!r} is not a standard strategy")
    symbols = {}
    for symbol, variant in _mapping(row, f"execution.confirmed_entry.{strategy_id}").items():
      if variant not in VARIANTS:
        raise ConfirmedEntryConfigError(f"execution.confirmed_entry.{strategy_id}.{symbol} must be one of {VARIANTS}, got {variant!r}")
      symbols[str(symbol).upper()] = str(variant)
    out[str(strategy_id)] = symbols
  return out


def settings_of(cfg: Any | None) -> dict[str, dict[str, str]]:
  return parse_confirmed_entry(getattr(getattr(cfg, "execution", None), "confirmed_entry", None))


def parse_baseline(section: Any) -> dict[str, dict[str, float]]:
  """``execution.confirmed_entry_baseline``: the V0 replay's mean R of each changed strategy x symbol, which the live guard prints beside the live figure."""
  if section is None:
    return {}
  out: dict[str, dict[str, float]] = {}
  for strategy_id, row in _mapping(section, "execution.confirmed_entry_baseline").items():
    symbols = {}
    for symbol, value in _mapping(row, f"execution.confirmed_entry_baseline.{strategy_id}").items():
      if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfirmedEntryConfigError(f"execution.confirmed_entry_baseline.{strategy_id}.{symbol} must be a number, got {value!r}")
      symbols[str(symbol).upper()] = float(value)
    out[str(strategy_id)] = symbols
  return out


def baseline_of(cfg: Any | None) -> dict[str, dict[str, float]]:
  return parse_baseline(getattr(getattr(cfg, "execution", None), "confirmed_entry_baseline", None))


async def guard_lines(client: Any, cfg: Any | None, settled: Sequence[Mapping[str, Any]], *, now: float) -> list[str]:
  """The live guard on ``/recon``, a report only: each changed strategy x symbol's settled mean R since it went live against its V0 replay, once it has both
  ``GUARD_MIN_TRADES`` live trades and ``GUARD_MIN_SECONDS`` behind it. The start is the first time this is asked, kept in Redis per strategy, symbol and variant."""
  table = settings_of(cfg)
  changed = [(symbol, strategy, variant) for strategy, row in table.items() for symbol, variant in row.items() if variant != V0]
  if not changed:
    return []
  baseline = baseline_of(cfg)
  lines, waiting = [], 0
  for symbol, strategy, variant in sorted(changed):
    key = f"{GUARD_SINCE_KEY}:{symbol}:{strategy}:{variant}"
    await client.set(key, int(now), nx=True)
    since = int(await client.get(key))
    trades = [float(r["net_r"]) for r in settled if r["symbol"] == symbol and r["strategy_id"] == strategy and int(r["closed_at"]) >= since]
    if len(trades) < GUARD_MIN_TRADES or now - since < GUARD_MIN_SECONDS:
      waiting += 1
      continue
    before = baseline.get(strategy, {}).get(symbol)
    lines.append(f"{symbol} {strategy} {variant}: live {sum(trades) / len(trades):+.2f}R over {len(trades)} · V0 replay {'n/a' if before is None else f'{before:+.2f}R'}")
  if waiting:
    lines.append(f"{waiting} of {len(changed)} changed strategy×symbol below {GUARD_MIN_TRADES} live trades or {GUARD_MIN_SECONDS // 86400} days")
  return ["", "<b>Confirmed entry (live vs V0 replay)</b>", *lines]


def catalog_id(match: Any) -> str:
  from app.analysis_client.provenance import CATALOG_TAG

  for tag in getattr(match, "tags", ()) or ():
    if str(tag).startswith(CATALOG_TAG):
      return str(tag)[len(CATALOG_TAG):]
  return ""


def variant_of(match: Any, cfg: Any | None) -> str:
  """The variant of this match's strategy on its symbol; ``v0`` for anything not Go-origin or not listed."""
  table = settings_of(cfg)
  if not table:
    return V0
  from app.analysis_client.provenance import GO_ORIGIN_TAG

  if GO_ORIGIN_TAG not in (getattr(match, "tags", ()) or ()):
    return V0
  return table.get(catalog_id(match), {}).get(str(getattr(match, "symbol", "")).upper(), V0)


def uses_choch(match: Any, cfg: Any | None) -> bool:
  return variant_of(match, cfg) in CHOCH_VARIANTS


@dataclass(frozen=True)
class StopBounds:
  """The order's stop distance in pips: ``fixed`` when the instrument has a fixed stop, else the envelope ``[minimum, maximum]``."""

  fixed: float | None
  minimum: float
  maximum: float


def stop_bounds(inst: Any) -> StopBounds:
  from app.autotrade.risk_capped_entry import entry_risk_settings

  entry_risk = entry_risk_settings(inst)
  if entry_risk.enforced:
    fixed = float(entry_risk.fixed_stop_pips)
    return StopBounds(fixed, fixed, fixed)
  reaction = getattr(getattr(inst, "execution", None), "reaction", None)
  low, high = getattr(reaction, "stop_min_pips", None), getattr(reaction, "stop_max_pips", None)
  if not high or not float(high) > 0:
    raise ConfirmedEntryConfigError("the instrument declares neither a fixed stop nor a stop envelope for the CHoCH entry")
  return StopBounds(None, float(low or 0.0), float(high))


@dataclass(frozen=True)
class Noise:
  """The buffer beyond a price on the lower timeframe: ``max(atr_multiple x simple ATR, spread_floor)``."""

  atr_multiple: float
  atr_length: int = 14
  spread_floor: float = 0.0  # price units


def noise_of(inst: Any, strategy_id: str, *, pip: float) -> Noise:
  """The strategy's own MATH1 noise multiple on the instrument, floored at its calibrated spread: ``invalidation_buffer_atr``, or ``stop_buffer_atr`` for the
  level/session strategies that name their buffer beyond the setup's edge that way."""
  runtime = getattr(getattr(inst, "analysis", None), "runtime", None)
  row = getattr(getattr(runtime, "strategies", None), strategy_id, None)
  multiple = next((v for v in (getattr(row, key, None) for key in NOISE_KEYS) if v is not None), None)
  if isinstance(multiple, bool) or not isinstance(multiple, (int, float)) or not multiple >= 0:
    raise ConfirmedEntryConfigError(f"analysis.strategies.{strategy_id} needs one of {NOISE_KEYS} >= 0 for the CHoCH buffer, got {multiple!r}")
  length = int(runtime.indicators.atr.length)
  return Noise(float(multiple), length, BUFFER_SPREAD_MULTIPLE * float(inst.calibrated_spread_pips) * pip)


def structure_timeframe(match: Any) -> str:
  from app.autotrade.go_containment import STRUCTURE_TIMEFRAME_TAG

  tag = next((str(t) for t in getattr(match, "tags", ()) or () if str(t).startswith(STRUCTURE_TIMEFRAME_TAG)), "")
  return (tag[len(STRUCTURE_TIMEFRAME_TAG):] or str(getattr(match, "structure_timeframe", "") or "") or str(getattr(match, "source_tf", "") or "") or "M5").upper()


@dataclass(frozen=True)
class Bar:
  t: int  # open time
  o: float
  h: float
  l: float
  c: float


@dataclass(frozen=True)
class Verdict:
  outcome: str  # WAITING | ENTERED (a usable CHoCH) | OUTSIDE_SETUP | SETUP_FAILED
  bar_ts: int | None = None  # open time of the deciding bar
  close: float | None = None
  swing: float | None = None  # the broken swing price
  reaction: float | None = None  # R_L
  buffer: float | None = None
  ltf_stop: float | None = None  # S_ltf
  last_bar_ts: int | None = None


def _buffers(bars: Sequence[Bar], noise: Noise) -> list[float]:
  """The buffer as of each bar: simple ATR of the true ranges up to and including it (fewer than ``atr_length`` at the start)."""
  ranges, out = [], []
  for i, b in enumerate(bars):
    previous = bars[i - 1].c if i else b.c
    ranges.append(max(b.h - b.l, abs(b.h - previous), abs(b.l - previous)))
    window = ranges[-noise.atr_length:]
    out.append(max(noise.atr_multiple * sum(window) / len(window), noise.spread_floor))
  return out


def scan(
  bars: Sequence[Bar], *, buy: bool, tap_ts: int, near: float, far: float, invalidation: float, noise: Noise, live_from: int = 0, level: bool = False,
) -> Verdict:
  """The CHoCH rule over closed bars. SELL is mirrored onto BUY: prices are multiplied by -1 and the bar's high/low swap. ``near`` is the band edge price reaches first,
  ``far`` the other one; ``level`` lets the reaction wick below the band down to the published invalidation."""
  sign = 1 if buy else -1
  values = [(sign * b.o, sign * (b.h if buy else b.l), sign * (b.l if buy else b.h), sign * b.c) for b in bars]
  buffers = _buffers(bars, noise)
  near_edge, far_edge, failed_below = sign * near, sign * far, sign * invalidation
  first = next((i for i, b in enumerate(bars) if b.t >= tap_ts), len(bars))
  reaction = float("inf")
  last_ts = bars[-1].t if bars else None
  for i in range(first, len(bars)):
    open_, high, low, close = values[i]
    buffer = buffers[i]
    if close < failed_below:
      return Verdict(SETUP_FAILED, bars[i].t, bars[i].c, buffer=buffer, last_bar_ts=last_ts)
    reaction = min(reaction, low)
    swing = None
    for p in range(i - PIVOT_BARS - 1, max(first, PIVOT_BARS) - 1, -1):
      peak = values[p][1]
      if all(peak > values[j][1] for j in range(p - PIVOT_BARS, p)) and all(peak >= values[j][1] for j in range(p + 1, p + PIVOT_BARS + 1)):
        swing = (p, peak)
        break
    if swing is None or not close > swing[1] or any(values[j][3] > swing[1] for j in range(swing[0] + 1, i)):
      continue  # no break of the latest swing on this bar
    if not (high > low and close > open_ and (close - open_) / (high - low) >= MIN_BODY_FRACTION):
      continue
    ltf_stop = reaction - buffer
    found = {
      "bar_ts": bars[i].t, "close": bars[i].c, "swing": sign * swing[1], "reaction": sign * reaction, "buffer": buffer, "ltf_stop": sign * ltf_stop, "last_bar_ts": last_ts,
    }
    floor = min(far_edge, failed_below) if level else far_edge - buffer
    if reaction < floor - 1e-9 or reaction > near_edge + 1e-9:
      return Verdict(OUTSIDE_SETUP, **found)
    if bars[i].t < live_from:
      continue  # a trigger whose moment has passed: wait for the next one
    return Verdict(ENTERED, **found)
  return Verdict(WAITING, last_bar_ts=last_ts)


@dataclass(frozen=True)
class Step:
  """What one worker cycle learned about one setup."""

  outcome: str
  variant: str
  ltf: str
  stop_pips: float = 0.0
  tap_ts: int = 0
  tap_close: int = 0
  verdict: Verdict = Verdict(WAITING)

  def evidence(self) -> dict[str, Any]:
    out: dict[str, Any] = {"ce_variant": self.variant, "ce_tap_ts": self.tap_ts, "ce_ltf": self.ltf}
    for key, value in (
      ("ce_choch_bar_ts", self.verdict.bar_ts), ("ce_choch_close", self.verdict.close), ("ce_broken_swing", self.verdict.swing),
      ("ce_reaction_extreme", self.verdict.reaction), ("ce_buffer", self.verdict.buffer), ("ce_ltf_stop", self.verdict.ltf_stop),
    ):
      if value is not None:
        out[key] = value
    return out


def _bar(row: Any) -> Bar:
  item = json.loads(row)
  return Bar(int(item["t"]), float(item["o"]), float(item["h"]), float(item["l"]), float(item["c"]))


async def load_bars(client: Any, symbol: str, timeframe: str, *, since: int, now: int, warmup: int = _WARMUP_BARS) -> list[Bar]:
  """Closed bars of ``bars:{SYMBOL}:{TF}``: those opening at or after ``since``, preceded by up to ``warmup`` earlier ones."""
  key = f"bars:{symbol.upper()}:{timeframe}"
  rows = list(await client.zrevrangebyscore(key, since - 1, "-inf", start=0, num=warmup)) if warmup else []
  rows += await client.zrangebyscore(key, since, now)
  seconds = _BAR_SECONDS[timeframe]
  return sorted((bar for bar in map(_bar, rows) if bar.t + seconds <= now), key=lambda bar: bar.t)


async def advance(client: Any, symbol: str, match: Any, variant: str, inst: Any, *, pip: float, quote: float, now: int) -> Step:
  """Judge one setup now. ``quote`` is the executable side (ask for BUY, bid for SELL): the order fills there, so the stop is measured from it."""
  from app.autotrade.reaction_freshness import confirmation_close_ts, freshness_settings

  buy = str(match.direction).upper() == "BUY"
  frame = structure_timeframe(match)
  ltf = LTF_FOR.get(frame, "M1")
  low, high = float(match.entry_low), float(match.entry_high)
  confirmed = confirmation_close_ts(match)
  seconds = _BAR_SECONDS.get(frame, 300)
  structure_bars = await load_bars(client, symbol, frame if frame in _BAR_SECONDS else "M5", since=confirmed - seconds, now=now, warmup=0)
  # A tap counts only inside the reaction window: a setup first judged after it must not reach back to a later bar.
  window_close = confirmed + freshness_settings(inst).max_minutes * 60
  tap = next((b for b in structure_bars if confirmed <= b.t + seconds <= window_close and b.l <= high and b.h >= low), None)
  if tap is None:
    return Step(EXPIRED_NO_TAP if now > window_close else WAITING, variant, ltf)
  tap_close = tap.t + seconds
  deadline = tap_close + EXPIRY_SECONDS
  ltf_seconds = _BAR_SECONDS[ltf]
  bars = await load_bars(client, symbol, ltf, since=tap.t, now=min(now, deadline))
  # Only the latest closed bar can be traded: an older trigger's close is no longer the market.
  live_from = bars[-1].t if bars and now - (bars[-1].t + ltf_seconds) <= ltf_seconds else now
  near, far = (high, low) if buy else (low, high)
  invalidation = getattr(match, "go_invalidation_price", None)
  verdict = scan(
    bars, buy=buy, tap_ts=tap.t, near=near, far=far, invalidation=far if invalidation is None else float(invalidation),
    noise=noise_of(inst, catalog_id(match), pip=pip), live_from=live_from, level=catalog_id(match) in LEVEL_STRATEGIES,
  )
  outcome, stop_pips = verdict.outcome, 0.0
  if outcome == ENTERED:
    bounds = stop_bounds(inst)
    risk_pips = ((quote - verdict.ltf_stop) if buy else (verdict.ltf_stop - quote)) / pip
    if risk_pips <= 0:
      outcome = WAITING
    elif risk_pips <= bounds.maximum + 1e-9:
      stop_pips = bounds.fixed if bounds.fixed is not None else max(bounds.minimum, round(risk_pips, 1))
    else:
      outcome = TOO_WIDE
  if outcome == WAITING and now > deadline:
    outcome = EXPIRED_NO_CHOCH
  return Step(outcome, variant, ltf, stop_pips, tap.t, tap_close, verdict)
