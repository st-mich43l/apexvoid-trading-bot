"""PR-SD1/SD1b: Supply/Demand enter on a lower-timeframe change of character out of the tapped zone (``execution.ltf_choch_entry``).

The Analysis Engine publishes the zone on the TAP (first return to its proximal edge). Nothing is bought on the touch. The entry waits for a lower-timeframe bar (M1 for
M5/M15 zones, M5 for H1 zones) that CLOSES through the latest swing formed since the tap, with a strong body. The stop is anchored to that reaction, not to the zone:

* R_L, the reaction extreme: the lowest (SELL: highest) lower-timeframe price from the tap to the CHoCH bar. It must lie inside the zone;
* S_ltf = R_L minus the noise buffer of the lower timeframe, ``max(invalidation_buffer_atr x ATR, buffer_spread_multiple x calibrated spread)``;
* the stop is always ``stop_pips``. With the quote within ``stop_pips`` of S_ltf: ONE market order, stop ``stop_pips`` from the fill (at or beyond S_ltf). With the quote
  farther: ONE limit order at the better price ``stop_pips`` from S_ltf, stop at S_ltf, resting until the tap's window ends. The price is never chased.

The zone gives the area and the invalidation only: a lower-timeframe close beyond its distal edge (less the buffer) before the CHoCH kills it, and no CHoCH within the
reaction freshness window (F1) expires it. Closed bars only. On an instrument without a fixed stop (FX) the stop distance is its stop envelope's maximum.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

# Imported by app.core.config to validate the section at load time: nothing from app at module level.
log = logging.getLogger(__name__)

WAITING = "waiting"
ENTERED = "entered"
LIMIT_PLACED = "limit_placed"
OUTSIDE_ZONE = "reaction_outside_zone"
EXPIRED_NO_CHOCH = "expired_no_ltf_choch"
ZONE_FAILED = "zone_failed"
ORDER_OUTCOMES = frozenset({ENTERED, LIMIT_PLACED})  # a plan is published: at the market, or as a resting limit
TERMINAL_OUTCOMES = frozenset({OUTSIDE_ZONE, EXPIRED_NO_CHOCH, ZONE_FAILED})
WAITING_REASON = "waiting_ltf_choch"
METRIC = "sd_entry"
WAIT_METRIC = "sd_wait_seconds"
CONFIRMATION_SOURCE_PREFIX = "ltf_choch_"

_BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
_KNOWN_KEYS = frozenset({"enabled_strategies", "stop_pips", "buffer_spread_multiple", "ltf_for", "pivot_bars", "min_body_fraction"})
_DEFAULT_LTF = {"M5": "M1", "M15": "M1", "H1": "M5"}
# Bars read before the tap, for the ATR and the pivot's left side. A count, not a time span, so a market gap does not starve them.
_WARMUP_BARS = 30


class LtfChochConfigError(ValueError):
  """``execution.ltf_choch_entry`` holds an unknown key or an unusable value."""


@dataclass(frozen=True)
class LtfChochSettings:
  enabled_strategies: tuple[str, ...] = ()
  stop_pips: float = 60.0
  buffer_spread_multiple: float = 1.0
  ltf_for: Mapping[str, str] = field(default_factory=lambda: dict(_DEFAULT_LTF))
  pivot_bars: int = 2
  min_body_fraction: float = 0.6


def _mapping(section: Any, name: str) -> Mapping[str, Any]:
  if isinstance(section, Mapping):
    return section
  if callable(getattr(section, "items", None)):  # a ConfigNode
    return dict(section.items())
  raise LtfChochConfigError(f"{name} must be a mapping, got {section!r}")


def parse_ltf_choch(section: Any) -> LtfChochSettings:
  """Fail-closed parse: an absent section enables no strategy; anything present must be exactly right."""
  if section is None:
    return LtfChochSettings()
  raw = _mapping(section, "execution.ltf_choch_entry")
  unknown = sorted(set(raw) - _KNOWN_KEYS)
  if unknown:
    raise LtfChochConfigError(f"execution.ltf_choch_entry has unknown keys {unknown}")
  strategies = raw.get("enabled_strategies", ())
  if isinstance(strategies, str) or not all(isinstance(item, str) for item in strategies):
    raise LtfChochConfigError("execution.ltf_choch_entry.enabled_strategies must be a list of strategy ids")
  stop, spread = raw.get("stop_pips", 60), raw.get("buffer_spread_multiple", 1.0)
  if isinstance(stop, bool) or not isinstance(stop, (int, float)) or not stop > 0:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.stop_pips must be > 0, got {stop!r}")
  if isinstance(spread, bool) or not isinstance(spread, (int, float)) or not spread >= 0:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.buffer_spread_multiple must be >= 0, got {spread!r}")
  ltf = {str(k).upper(): str(v).upper() for k, v in _mapping(raw.get("ltf_for", _DEFAULT_LTF), "ltf_for").items()}
  if any(k not in _BAR_SECONDS or v not in _BAR_SECONDS or _BAR_SECONDS[v] >= _BAR_SECONDS[k] for k, v in ltf.items()):
    raise LtfChochConfigError(f"execution.ltf_choch_entry.ltf_for must map a zone timeframe to a lower one, got {ltf!r}")
  pivot = raw.get("pivot_bars", 2)
  if isinstance(pivot, bool) or not isinstance(pivot, int) or pivot < 1:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.pivot_bars must be an integer >= 1, got {pivot!r}")
  body = raw.get("min_body_fraction", 0.6)
  if isinstance(body, bool) or not isinstance(body, (int, float)) or not 0 <= body <= 1:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.min_body_fraction must be in [0, 1], got {body!r}")
  return LtfChochSettings(tuple(strategies), float(stop), float(spread), ltf, pivot, float(body))


def entry_settings(cfg: Any | None) -> LtfChochSettings:
  return parse_ltf_choch(getattr(getattr(cfg, "execution", None), "ltf_choch_entry", None))


def catalog_id(match: Any) -> str:
  from app.analysis_client.provenance import CATALOG_TAG

  for tag in getattr(match, "tags", ()) or ():
    if str(tag).startswith(CATALOG_TAG):
      return str(tag)[len(CATALOG_TAG):]
  return ""


def applies(match: Any, settings: LtfChochSettings) -> bool:
  if not settings.enabled_strategies:
    return False
  from app.analysis_client.provenance import GO_ORIGIN_TAG

  return GO_ORIGIN_TAG in (getattr(match, "tags", ()) or ()) and catalog_id(match) in settings.enabled_strategies


def stop_pips_of(inst: Any, settings: LtfChochSettings) -> float:
  """The order's stop distance. ``stop_pips`` belongs to the fixed stop (XAU); any other instrument uses its stop envelope's maximum."""
  from app.autotrade.risk_capped_entry import entry_risk_settings

  if entry_risk_settings(inst).enforced:
    return settings.stop_pips
  cap = getattr(getattr(getattr(inst, "execution", None), "reaction", None), "stop_max_pips", None)
  if not cap or not float(cap) > 0:
    raise LtfChochConfigError("the instrument declares neither a fixed stop nor a stop envelope for the LTF CHoCH entry")
  return float(cap)


@dataclass(frozen=True)
class Noise:
  """The buffer beyond a price on the lower timeframe: ``max(atr_multiple x simple ATR, spread_floor)``."""

  atr_multiple: float
  atr_length: int = 14
  spread_floor: float = 0.0  # price units


def noise_of(inst: Any, strategy_id: str, settings: LtfChochSettings, *, pip: float) -> Noise:
  """The strategy's own noise multiple (``analysis.strategies.<id>.invalidation_buffer_atr``) on the instrument, floored at its calibrated spread."""
  runtime = getattr(getattr(inst, "analysis", None), "runtime", None)
  multiple = getattr(getattr(getattr(runtime, "strategies", None), strategy_id, None), "invalidation_buffer_atr", None)
  if isinstance(multiple, bool) or not isinstance(multiple, (int, float)) or not multiple >= 0:
    raise LtfChochConfigError(f"analysis.strategies.{strategy_id}.invalidation_buffer_atr must be >= 0 for the LTF CHoCH buffer, got {multiple!r}")
  length = int(runtime.indicators.atr.length)
  return Noise(float(multiple), length, settings.buffer_spread_multiple * float(inst.calibrated_spread_pips) * pip)


def ltf_of(match: Any, settings: LtfChochSettings) -> str:
  from app.autotrade.go_containment import STRUCTURE_TIMEFRAME_TAG

  tag = next((str(t) for t in getattr(match, "tags", ()) or () if str(t).startswith(STRUCTURE_TIMEFRAME_TAG)), "")
  zone_tf = (tag[len(STRUCTURE_TIMEFRAME_TAG):] or str(getattr(match, "structure_timeframe", "") or "") or "M5").upper()
  return settings.ltf_for.get(zone_tf, "M1")


@dataclass(frozen=True)
class Bar:
  t: int  # open time
  o: float
  h: float
  l: float
  c: float


@dataclass(frozen=True)
class Verdict:
  outcome: str  # WAITING | ENTERED (a usable CHoCH) | OUTSIDE_ZONE | ZONE_FAILED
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


def _scan(
  bars: Sequence[Bar], *, sign: int, tap_ts: int, proximal: float, distal: float, noise: Noise, pivot_bars: int, min_body: float, live_from: int,
) -> Verdict:
  """One direction's rule over closed bars. ``sign`` mirrors SELL onto BUY: prices are multiplied by it and the bar's high/low swap."""
  values = [(sign * b.o, sign * (b.h if sign > 0 else b.l), sign * (b.l if sign > 0 else b.h), sign * b.c) for b in bars]
  buffers = _buffers(bars, noise)
  near_edge, far_edge = sign * proximal, sign * distal
  first = next((i for i, b in enumerate(bars) if b.t >= tap_ts), len(bars))
  reaction = float("inf")
  last_ts = bars[-1].t if bars else None
  for i in range(first, len(bars)):
    open_, high, low, close = values[i]
    buffer = buffers[i]
    if close < far_edge - buffer:
      return Verdict(ZONE_FAILED, bars[i].t, bars[i].c, buffer=buffer, last_bar_ts=last_ts)
    reaction = min(reaction, low)
    swing = None
    for p in range(i - pivot_bars - 1, max(first, pivot_bars) - 1, -1):
      peak = values[p][1]
      if all(peak > values[j][1] for j in range(p - pivot_bars, p)) and all(peak >= values[j][1] for j in range(p + 1, p + pivot_bars + 1)):
        swing = (p, peak)
        break
    if swing is None or not close > swing[1] or any(values[j][3] > swing[1] for j in range(swing[0] + 1, i)):
      continue  # no break of the latest swing on this bar
    if not (high > low and close > open_ and (close - open_) / (high - low) >= min_body):
      continue
    ltf_stop = reaction - buffer
    found = {
      "bar_ts": bars[i].t, "close": bars[i].c, "swing": sign * swing[1], "reaction": sign * reaction, "buffer": buffer, "ltf_stop": sign * ltf_stop, "last_bar_ts": last_ts,
    }
    if reaction < far_edge - buffer - 1e-9 or reaction > near_edge + 1e-9:
      return Verdict(OUTSIDE_ZONE, **found)
    if bars[i].t < live_from:
      continue  # a trigger whose moment has passed: wait for the next one
    return Verdict(ENTERED, **found)
  return Verdict(WAITING, last_bar_ts=last_ts)


def buy_choch(
  bars: Sequence[Bar], *, tap_ts: int, proximal: float, distal: float, noise: Noise, pivot_bars: int = 2, min_body: float = 0.6, live_from: int = 0,
) -> Verdict:
  """BUY: a close above the latest swing high formed since the tap, out of a low inside the zone."""
  return _scan(bars, sign=1, tap_ts=tap_ts, proximal=proximal, distal=distal, noise=noise, pivot_bars=pivot_bars, min_body=min_body, live_from=live_from)


def sell_choch(
  bars: Sequence[Bar], *, tap_ts: int, proximal: float, distal: float, noise: Noise, pivot_bars: int = 2, min_body: float = 0.6, live_from: int = 0,
) -> Verdict:
  """SELL: the mirror, a close below the latest swing low formed since the tap, out of a high inside the zone."""
  return _scan(bars, sign=-1, tap_ts=tap_ts, proximal=proximal, distal=distal, noise=noise, pivot_bars=pivot_bars, min_body=min_body, live_from=live_from)


def limit_price_of(ltf_stop: float, *, buy: bool, stop_distance: float, digits: int) -> float:
  """The better entry: ``stop_distance`` from S_ltf, rounded toward it so the fixed stop never ends up inside S_ltf."""
  exact = Decimal(str(round(ltf_stop + (stop_distance if buy else -stop_distance), digits + 4)))
  return float(exact.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_FLOOR if buy else ROUND_CEILING))


@dataclass(frozen=True)
class Step:
  """What one worker cycle learned about one tapped zone."""

  outcome: str
  ltf: str
  proximal: float
  distal: float
  stop_pips: float
  tap_ts: int
  verdict: Verdict
  expires_at: int = 0  # the end of the tap's window: a resting limit is withdrawn then
  limit_price: float | None = None  # set with LIMIT_PLACED

  def evidence(self) -> dict[str, Any]:
    out: dict[str, Any] = {"sd_tap_ts": self.tap_ts, "sd_ltf": self.ltf, "sd_zone_proximal": self.proximal, "sd_zone_distal": self.distal}
    for key, value in (
      ("sd_choch_bar_ts", self.verdict.bar_ts), ("sd_choch_close", self.verdict.close), ("sd_broken_swing", self.verdict.swing),
      ("sd_reaction_extreme", self.verdict.reaction), ("sd_buffer", self.verdict.buffer), ("sd_ltf_stop", self.verdict.ltf_stop),
    ):
      if value is not None:
        out[key] = value
    return out


def _bar(row: Any) -> Bar:
  item = json.loads(row)
  return Bar(int(item["t"]), float(item["o"]), float(item["h"]), float(item["l"]), float(item["c"]))


async def load_bars(client: Any, symbol: str, timeframe: str, *, since: int, now: int) -> list[Bar]:
  """Closed bars of ``bars:{SYMBOL}:{TF}``: those opening at or after ``since``, preceded by up to ``_WARMUP_BARS`` earlier ones."""
  key = f"bars:{symbol.upper()}:{timeframe}"
  rows = list(await client.zrevrangebyscore(key, since - 1, "-inf", start=0, num=_WARMUP_BARS))
  rows += await client.zrangebyscore(key, since, now)
  seconds = _BAR_SECONDS[timeframe]
  return sorted((bar for bar in map(_bar, rows) if bar.t + seconds <= now), key=lambda bar: bar.t)


async def advance(client: Any, symbol: str, match: Any, settings: LtfChochSettings, inst: Any, *, pip: float, quote: float, now: int) -> Step:
  """Judge one tapped zone now. ``quote`` is the executable side (ask for BUY, bid for SELL): the order fills there, so it is held to the stop distance too."""
  from app.autotrade.execution_confirmation import parse_bar_timestamp
  from app.autotrade.reaction_freshness import freshness_settings

  buy = str(match.direction).upper() == "BUY"
  # The tap envelope's entry band is the whole zone: the edge price reaches first is proximal.
  proximal, distal = (float(match.entry_high), float(match.entry_low)) if buy else (float(match.entry_low), float(match.entry_high))
  stop_pips = stop_pips_of(inst, settings)
  stop_distance = stop_pips * pip
  ltf = ltf_of(match, settings)
  seconds = _BAR_SECONDS[ltf]
  tap_ts = parse_bar_timestamp(match.confirmation_bar_ts) or int(match.issued_at)
  tap_close = tap_ts + _BAR_SECONDS.get(str(match.source_tf).upper(), 300)
  deadline = tap_close + freshness_settings(inst).max_minutes * 60
  bars = await load_bars(client, symbol, ltf, since=tap_ts, now=min(now, deadline))
  # Only the latest closed bar can be traded: an older trigger's close is no longer the market.
  live_from = bars[-1].t if bars and now - (bars[-1].t + seconds) <= seconds else now
  verdict = (buy_choch if buy else sell_choch)(
    bars, tap_ts=tap_ts, proximal=proximal, distal=distal, noise=noise_of(inst, catalog_id(match), settings, pip=pip),
    pivot_bars=settings.pivot_bars, min_body=settings.min_body_fraction, live_from=live_from,
  )
  outcome, limit_price = verdict.outcome, None
  if outcome == ENTERED:
    risk = (quote - verdict.ltf_stop) if buy else (verdict.ltf_stop - quote)
    if risk <= 0:
      outcome = WAITING
    elif risk > stop_distance + 1e-9:
      # Too far from the reaction for the fixed stop at the market: wait for the price where it fits. No order is placed once the window is over.
      outcome = LIMIT_PLACED if now < deadline else EXPIRED_NO_CHOCH
      if outcome == LIMIT_PLACED:
        limit_price = limit_price_of(verdict.ltf_stop, buy=buy, stop_distance=stop_distance, digits=int(inst.units.price_digits))
  if outcome == WAITING and now > deadline:
    outcome = EXPIRED_NO_CHOCH
  return Step(outcome, ltf, proximal, distal, stop_pips, tap_ts, verdict, deadline, limit_price)
