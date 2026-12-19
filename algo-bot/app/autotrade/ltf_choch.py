"""PR-SD1: Supply/Demand enter on a lower-timeframe change of character inside a window above the structural stop (``execution.ltf_choch_entry``).

The Analysis Engine publishes the zone on the TAP (first return to its proximal edge) with S, the structural stop. Nothing is bought on the touch. The entry waits for:

* price inside the window, ``near``..``far`` pips beyond S (BUY: above S; SELL: below), and
* a lower-timeframe bar (M1 for M5/M15 zones, M5 for H1 zones) that CLOSES through the latest swing formed since the tap, with a strong body.

Then ONE market order with its stop exactly ``far`` pips from the fill, which is always at or beyond S. A CHoCH that closes past the window is not chased; a close through S kills the
zone; no CHoCH within the reaction freshness window (F1) expires it. Closed bars only. On an instrument without a fixed stop (FX) the window is its stop envelope (min, max).
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

# Imported by app.core.config to validate the section at load time: nothing from app at module level.
log = logging.getLogger(__name__)

WAITING = "waiting"
ENTERED = "entered"
OUTSIDE_WINDOW = "choch_outside_window"
EXPIRED_NO_CHOCH = "expired_no_ltf_choch"
ZONE_FAILED = "zone_failed"
TERMINAL_OUTCOMES = frozenset({OUTSIDE_WINDOW, EXPIRED_NO_CHOCH, ZONE_FAILED})
WAITING_REASON = "waiting_ltf_choch"
METRIC = "sd_entry"
WAIT_METRIC = "sd_wait_seconds"
CONFIRMATION_SOURCE_PREFIX = "ltf_choch_"

_BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
_KNOWN_KEYS = frozenset({"enabled_strategies", "window_far_pips", "window_near_pips", "ltf_for", "pivot_bars", "min_body_fraction"})
_DEFAULT_LTF = {"M5": "M1", "M15": "M1", "H1": "M5"}


class LtfChochConfigError(ValueError):
  """``execution.ltf_choch_entry`` holds an unknown key or an unusable value."""


@dataclass(frozen=True)
class LtfChochSettings:
  enabled_strategies: tuple[str, ...] = ()
  window_far_pips: float = 60.0
  window_near_pips: float = 40.0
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
  far, near = raw.get("window_far_pips", 60), raw.get("window_near_pips", 40)
  if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (far, near)) or not 0 < near < far:
    raise LtfChochConfigError(f"execution.ltf_choch_entry needs 0 < window_near_pips < window_far_pips, got {near!r}, {far!r}")
  ltf = {str(k).upper(): str(v).upper() for k, v in _mapping(raw.get("ltf_for", _DEFAULT_LTF), "ltf_for").items()}
  if any(k not in _BAR_SECONDS or v not in _BAR_SECONDS or _BAR_SECONDS[v] >= _BAR_SECONDS[k] for k, v in ltf.items()):
    raise LtfChochConfigError(f"execution.ltf_choch_entry.ltf_for must map a zone timeframe to a lower one, got {ltf!r}")
  pivot = raw.get("pivot_bars", 2)
  if isinstance(pivot, bool) or not isinstance(pivot, int) or pivot < 1:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.pivot_bars must be an integer >= 1, got {pivot!r}")
  body = raw.get("min_body_fraction", 0.6)
  if isinstance(body, bool) or not isinstance(body, (int, float)) or not 0 <= body <= 1:
    raise LtfChochConfigError(f"execution.ltf_choch_entry.min_body_fraction must be in [0, 1], got {body!r}")
  return LtfChochSettings(tuple(strategies), float(far), float(near), ltf, pivot, float(body))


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


def window_pips(inst: Any, settings: LtfChochSettings) -> tuple[float, float]:
  """(near, far) pips beyond S. The configured window belongs to the fixed stop (XAU); any other instrument uses its stop envelope."""
  from app.autotrade.risk_capped_entry import entry_risk_settings

  if entry_risk_settings(inst).enforced:
    return settings.window_near_pips, settings.window_far_pips
  envelope = getattr(getattr(inst, "execution", None), "reaction", None)
  near, far = getattr(envelope, "stop_min_pips", None), getattr(envelope, "stop_max_pips", None)
  if not near or not far or not 0 < float(near) <= float(far):
    raise LtfChochConfigError("the instrument declares neither a fixed stop nor a stop envelope for the LTF CHoCH window")
  return float(near), float(far)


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
  outcome: str  # WAITING | ENTERED | OUTSIDE_WINDOW | ZONE_FAILED
  bar_ts: int | None = None  # open time of the deciding bar
  close: float | None = None
  swing: float | None = None  # the broken swing price
  last_bar_ts: int | None = None


def _scan(bars: Sequence[Bar], *, sign: int, tap_ts: int, stop: float, near: float, far: float, pivot_bars: int, min_body: float, live_from: int) -> Verdict:
  """One direction's rule over closed bars. ``sign`` mirrors SELL onto BUY: prices are multiplied by it and the bar's high/low swap."""
  values = [(sign * b.o, sign * (b.h if sign > 0 else b.l), sign * (b.l if sign > 0 else b.h), sign * b.c) for b in bars]
  floor, near_edge, far_edge = sign * stop, sign * stop + near, sign * stop + far
  first = next((i for i, b in enumerate(bars) if b.t >= tap_ts), len(bars))
  entered = False
  last_ts = bars[-1].t if bars else None
  for i in range(first, len(bars)):
    open_, high, low, close = values[i]
    if close < floor:
      return Verdict(ZONE_FAILED, bars[i].t, bars[i].c, last_bar_ts=last_ts)
    entered = entered or low <= far_edge
    swing = None
    for p in range(i - pivot_bars - 1, max(first, pivot_bars) - 1, -1):
      peak = values[p][1]
      if all(peak > values[j][1] for j in range(p - pivot_bars, p)) and all(peak >= values[j][1] for j in range(p + 1, p + pivot_bars + 1)):
        swing = (p, peak)
        break
    if not entered or swing is None or not close > swing[1] or any(values[j][3] > swing[1] for j in range(swing[0] + 1, i)):
      continue  # no break of the latest swing on this bar
    if not (high > low and close > open_ and (close - open_) / (high - low) >= min_body):
      continue
    found = {"bar_ts": bars[i].t, "close": bars[i].c, "swing": sign * swing[1], "last_bar_ts": last_ts}
    if close > far_edge + 1e-9:
      return Verdict(OUTSIDE_WINDOW, **found)
    if close < near_edge - 1e-9 or bars[i].t < live_from:
      continue  # below the window, or a trigger whose moment has passed: wait for the next one
    return Verdict(ENTERED, **found)
  return Verdict(WAITING, last_bar_ts=last_ts)


def buy_choch(bars: Sequence[Bar], *, tap_ts: int, stop: float, near: float, far: float, pivot_bars: int = 2, min_body: float = 0.6, live_from: int = 0) -> Verdict:
  """BUY: after price entered the window (S + far or lower), a close above the latest swing high formed since the tap."""
  return _scan(bars, sign=1, tap_ts=tap_ts, stop=stop, near=near, far=far, pivot_bars=pivot_bars, min_body=min_body, live_from=live_from)


def sell_choch(bars: Sequence[Bar], *, tap_ts: int, stop: float, near: float, far: float, pivot_bars: int = 2, min_body: float = 0.6, live_from: int = 0) -> Verdict:
  """SELL: the mirror, a close below the latest swing low formed since the tap."""
  return _scan(bars, sign=-1, tap_ts=tap_ts, stop=stop, near=near, far=far, pivot_bars=pivot_bars, min_body=min_body, live_from=live_from)


@dataclass(frozen=True)
class Step:
  """What one worker cycle learned about one tapped zone."""

  outcome: str
  ltf: str
  stop_structural: float  # S
  window_low: float
  window_high: float
  far_pips: float
  tap_ts: int
  verdict: Verdict

  def evidence(self) -> dict[str, Any]:
    out: dict[str, Any] = {
      "sd_tap_ts": self.tap_ts, "sd_ltf": self.ltf, "sd_structural_stop": self.stop_structural,
      "sd_window_low": self.window_low, "sd_window_high": self.window_high,
    }
    if self.verdict.bar_ts is not None:
      out["sd_choch_bar_ts"] = self.verdict.bar_ts
      out["sd_choch_close"] = self.verdict.close
    if self.verdict.swing is not None:
      out["sd_broken_swing"] = self.verdict.swing
    return out


async def load_bars(client: Any, symbol: str, timeframe: str, *, since: int, now: int) -> list[Bar]:
  """Closed bars of ``bars:{SYMBOL}:{TF}`` opening at or after ``since``."""
  rows = await client.zrangebyscore(f"bars:{symbol.upper()}:{timeframe}", since, now)
  seconds = _BAR_SECONDS[timeframe]
  bars = []
  for row in rows:
    item = json.loads(row)
    if int(item["t"]) + seconds <= now:
      bars.append(Bar(int(item["t"]), float(item["o"]), float(item["h"]), float(item["l"]), float(item["c"])))
  return sorted(bars, key=lambda bar: bar.t)


async def advance(client: Any, symbol: str, match: Any, settings: LtfChochSettings, inst: Any, *, pip: float, quote: float, now: int) -> Step:
  """Judge one tapped zone now. ``quote`` is the executable side (ask for BUY, bid for SELL): the order fills there, so it is held to the window too."""
  from app.autotrade.execution_confirmation import parse_bar_timestamp
  from app.autotrade.reaction_freshness import freshness_settings

  buy = str(match.direction).upper() == "BUY"
  stop = float(match.go_invalidation_price)
  near_pips, far_pips = window_pips(inst, settings)
  near, far = near_pips * pip, far_pips * pip
  ltf = ltf_of(match, settings)
  seconds = _BAR_SECONDS[ltf]
  tap_ts = parse_bar_timestamp(match.confirmation_bar_ts) or int(match.issued_at)
  tap_close = tap_ts + _BAR_SECONDS.get(str(match.source_tf).upper(), 300)
  deadline = tap_close + freshness_settings(inst).max_minutes * 60
  bars = await load_bars(client, symbol, ltf, since=tap_ts - 4 * settings.pivot_bars * seconds, now=min(now, deadline))
  # Only the latest closed bar can be traded: an older trigger's close is no longer the market.
  live_from = bars[-1].t if bars and now - (bars[-1].t + seconds) <= seconds else now
  verdict = (buy_choch if buy else sell_choch)(
    bars, tap_ts=tap_ts, stop=stop, near=near, far=far, pivot_bars=settings.pivot_bars, min_body=settings.min_body_fraction, live_from=live_from,
  )
  outcome = verdict.outcome
  if outcome == ENTERED:
    if (buy and quote > stop + far + 1e-9) or (not buy and quote < stop - far - 1e-9):
      outcome = OUTSIDE_WINDOW
    elif (buy and quote < stop) or (not buy and quote > stop):
      outcome = WAITING
  if outcome == WAITING and now > deadline:
    outcome = EXPIRED_NO_CHOCH
  low, high = (stop + near, stop + far) if buy else (stop - far, stop - near)
  return Step(outcome, ltf, stop, low, high, far_pips, tap_ts, verdict)
