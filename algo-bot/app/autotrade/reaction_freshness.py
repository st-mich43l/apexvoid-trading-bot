"""F1: a confirmed reaction may be ENTERED for a limited time (``execution.reaction_freshness``).

A zone strategy confirms its reaction once, on a closed bar, and the opportunity then lives for hours. The price that comes back much later is usually a move through the
zone, not the reaction that was confirmed. While ``mode: enforce``, a standard XAU Auto Algo setup may be entered only until ``max_minutes`` after the close of its
confirmation bar: a setup still waiting then expires ``reaction_stale``, and a published plan's ENTRY window ends there (resting legs are withdrawn by the executor;
filled legs keep their stop and targets). Scalps, one-price Trendline plans, FX and Manual /algo are exempt. docs/strategies/f1-reaction-freshness.md.

Bar times on a match are OPEN times (Go publishes at the close, one bar later), so the confirmation close is the open time plus one bar of the match's timeframe.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# This module is imported by app.core.config to validate the section at load time, so it imports nothing from app at module level (the strategy catalog reads the
# configuration on import).
log = logging.getLogger(__name__)

MODE_OFF = "off"
MODE_ENFORCE = "enforce"
REACTION_STALE = "reaction_stale"
METRIC = "reaction_freshness_expired"
MINIMUM_MINUTES, MAXIMUM_MINUTES = 5, 1440
DEFAULT_MINUTES = 60

_KNOWN_KEYS = frozenset({"mode", "max_minutes"})
_BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
_ATR_PERIOD = 14


class ReactionFreshnessConfigError(ValueError):
  """``execution.reaction_freshness`` holds an unknown key or an unusable value."""


@dataclass(frozen=True)
class FreshnessSettings:
  mode: str = MODE_OFF
  max_minutes: int = DEFAULT_MINUTES

  @property
  def enforced(self) -> bool:
    return self.mode == MODE_ENFORCE


def parse_reaction_freshness(section: Any) -> FreshnessSettings:
  """Fail-closed parse: an absent section is off; anything present must be exactly right."""
  if section is None:
    return FreshnessSettings()
  if not isinstance(section, Mapping):
    # A ConfigNode exposes keys()/items() without being a Mapping.
    if not callable(getattr(section, "items", None)):
      raise ReactionFreshnessConfigError(f"execution.reaction_freshness must be a mapping, got {section!r}")
    section = dict(section.items())
  unknown = sorted(set(section) - _KNOWN_KEYS)
  if unknown:
    raise ReactionFreshnessConfigError(f"execution.reaction_freshness has unknown keys {unknown}")
  mode = section.get("mode", MODE_OFF)
  # An unquoted YAML ``off`` loads as False; it means off. ``True`` is never accepted as enforce.
  if mode is False:
    mode = MODE_OFF
  mode = str(mode).strip().lower()
  if mode not in (MODE_OFF, MODE_ENFORCE):
    raise ReactionFreshnessConfigError(f"execution.reaction_freshness.mode must be off or enforce, got {section.get('mode')!r}")
  minutes = section.get("max_minutes", DEFAULT_MINUTES)
  if isinstance(minutes, bool) or not isinstance(minutes, int) or not MINIMUM_MINUTES <= minutes <= MAXIMUM_MINUTES:
    raise ReactionFreshnessConfigError(
      f"execution.reaction_freshness.max_minutes must be an integer {MINIMUM_MINUTES}-{MAXIMUM_MINUTES}, got {minutes!r}",
    )
  return FreshnessSettings(mode=mode, max_minutes=minutes)


def freshness_settings(cfg: Any | None) -> FreshnessSettings:
  """The settings of an instrument context (the instrument pack's override is already merged in)."""
  return parse_reaction_freshness(getattr(getattr(cfg, "execution", None), "reaction_freshness", None))


def in_scope(match: Any) -> bool:
  """Standard (non-scalp) XAU, Go-origin, zone entry: the plans this rule may bound."""
  from app.analysis_client.provenance import GO_ORIGIN_TAG
  from app.autotrade.strategy_match import is_single_price_match
  from app.autotrade.strategy_taxonomy import is_m1_scalp_strategy, is_scalp_strategy

  strategy = str(getattr(match, "strategy", "") or "")
  return (
    str(getattr(match, "symbol", "")).upper() in {"XAU", "XAUUSD"}
    and GO_ORIGIN_TAG in tuple(getattr(match, "tags", ()) or ())
    and not is_scalp_strategy(strategy, strategy_mode=str(getattr(match, "strategy_mode", "") or "") or None)
    and not is_m1_scalp_strategy(strategy)
    and not is_single_price_match(match)
  )


def applies(match: Any, settings: FreshnessSettings) -> bool:
  return settings.enforced and in_scope(match)


def confirmation_close_ts(match: Any) -> int:
  """Close of the confirmation bar (fallback: of the bar the opportunity was created on)."""
  from app.autotrade.execution_confirmation import parse_bar_timestamp

  opened = parse_bar_timestamp(getattr(match, "confirmation_bar_ts", None)) or int(match.issued_at)
  return int(opened) + _BAR_SECONDS.get(str(getattr(match, "source_tf", "") or "").upper(), 300)


def deadline_ts(match: Any, settings: FreshnessSettings) -> int:
  return confirmation_close_ts(match) + settings.max_minutes * 60


def age_seconds(match: Any, now: int) -> int:
  return int(now) - confirmation_close_ts(match)


def is_stale(match: Any, settings: FreshnessSettings, now: int) -> bool:
  """The reaction may be entered while its age is at most ``max_minutes``."""
  return int(now) > deadline_ts(match, settings)


async def release_thesis_after_unfilled_expiry(client: Any, event: Mapping[str, Any]) -> bool:
  """A capped plan that lapsed with nothing filled gives its thesis back, so a NEW confirmed reaction at the same structure can trade.

  The executor publishes ``plan_expired`` only for a plan with no position. Only a plan whose entry window this rule shortened (``entry.expires_at`` before the plan's own
  ``expires_at``) is released, so with the rule off nothing changes. Never raises: evidence and bookkeeping must not stop event ingestion.
  """
  from app.autotrade.setup_lifecycle import load_setup, release_active_thesis
  from app.autotrade.trade_plan_stream import plan_key

  try:
    if str(event.get("type") or "") != "plan_expired":
      return False
    plan_id = str(event.get("group_id") or event.get("candidate_id") or "").strip()
    if not plan_id.startswith("v8:"):
      return False
    raw = await client.get(plan_key(plan_id))
    if raw is None:
      return False
    plan = json.loads(raw)
    if not int(plan["entry"]["expires_at"]) < int(plan["expires_at"]):
      return False
    setup_id = str(plan["setup_id"])
    record = await load_setup(client, setup_id)
    if record is None:
      return False
    await release_active_thesis(client, symbol=record.symbol, thesis_id=record.thesis_id, setup_id=setup_id)
    return True
  except Exception:
    log.exception("reaction freshness thesis release failed event_type=%s", event.get("type"))
    return False


def approach_body_atr(bars: list[tuple[int, float, float, float, float]], *, direction: str, fill_ts: int) -> float | None:
  """Body of the last M5 bar CLOSED before the fill, in M5 ATR(14), positive when the bar moved AGAINST the trade. Evidence only.

  ``bars`` are ``(open_time, open, high, low, close)`` ascending; ``None`` when too few closed bars are available.
  """
  closed = [bar for bar in bars if bar[0] + _BAR_SECONDS["M5"] <= fill_ts]
  if len(closed) <= _ATR_PERIOD:
    return None
  window = closed[-(_ATR_PERIOD + 1):]
  ranges = [max(bar[2] - bar[3], abs(bar[2] - previous[4]), abs(bar[3] - previous[4])) for previous, bar in zip(window, window[1:])]
  atr = sum(ranges) / len(ranges)
  if atr <= 0:
    return None
  body = closed[-1][4] - closed[-1][1]
  against = -body if str(direction).upper() == "BUY" else body
  return round(against / atr, 4)


async def stamp_fill_evidence(client: Any, event: Mapping[str, Any]) -> bool:
  """At the first fill of a standard XAU plan: how old the confirmed reaction was, and how price approached. Evidence only; never raises.

  Stamped whatever the mode, so the data keeps accumulating if the rule is rolled back.
  """
  from app.autotrade.trade_plan_stream import plan_key
  from app.persistence import store

  try:
    plan_id = str(event.get("group_id") or event.get("candidate_id") or "").strip()
    if not plan_id.startswith("v8:"):
      return False
    raw = await client.get(plan_key(plan_id))
    if raw is None:
      return False
    plan = json.loads(raw)
    analysis = plan["analysis"]
    if str(plan.get("symbol", "")).upper() not in {"XAU", "XAUUSD"} or str(plan.get("exposure_lane") or "") == "scalp":
      return False
    filled_at = await store.first_fill_to_stamp(plan_id)
    if filled_at is None:
      return False
    closed = int(analysis["confirmation_bar_ts"]) + _BAR_SECONDS.get(str(analysis.get("confirmation_timeframe") or "").upper(), 300)
    rows = await client.zrevrangebyscore(f"bars:{str(plan['symbol']).upper()}:M5", filled_at, filled_at - 6 * 3600)
    bars = sorted(
      (int(bar["t"]), float(bar["o"]), float(bar["h"]), float(bar["l"]), float(bar["c"]))
      for bar in (json.loads(row) for row in rows)
    )
    await store.stamp_fill_reaction_evidence(
      plan_id,
      confirmation_age_seconds=filled_at - closed,
      approach_body_atr=approach_body_atr(bars, direction=str(analysis["direction"]), fill_ts=filled_at),
    )
    return True
  except Exception:
    log.exception("reaction freshness fill evidence failed event_type=%s", event.get("type"))
    return False
