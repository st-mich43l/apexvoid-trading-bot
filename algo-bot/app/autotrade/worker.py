"""Redis worker for ApexVoid Algo strategies and execution delivery.

The private OHLC strategies consume cTrader bars directly.  Scanner detectors
may also publish a typed completed strategy match; the worker transports that
decision to the executor without confirming it again or routing it by regime.
It never parses rendered Telegram text or imports scanner detector functions.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import asyncio
import hashlib
import json
import logging
import math
from typing import Any, Awaitable, Callable

from app.persistence import redis_state
from app.runtime.instruments import (
  EffectiveInstrumentError,
  enabled_instruments,
  for_instrument,
  live_instruments,
)
from app.analysis_client.provenance import GO_ORIGIN_TAG
from app.autotrade.go_containment import match_containment_reason
from app.autotrade.go_plan_cancel import read_plan_cancel
from app.autotrade.go_live_opportunities import go_live_opportunity_ids
from app.autotrade.go_opportunity_policy import (
  go_arbitration_key,
  opportunity_id_for_match_id,
)
from app.autotrade.go_zone_book import ZoneBookState, read_go_zone_book
from app.autotrade import units
from app.autotrade.execution_intent import execution_intent_for_match
from app.core import instrument_geometry
from app.autotrade.cycle_publish import (
  acquire_owned_lock,
  autonomous_cycle_owner_key,
  publish_ranked_cycle,
  release_owned_lock,
)
from app.autotrade.arbitration import (
  ArbitrationResult,
  CandidatePublicationResult,
  ExecutionIntent,
  arbitrate_execution_intents,
)
from app.autotrade.execution_policy import (
  evaluate_execution_policy,
  room_cap_pips,
)
from app.autotrade.active_exposure import (
  XAU_OPPOSITE_SEPARATION_SATISFIED,
  evaluate_entry_against_exposure,
  evaluate_opposite_exposure,
  load_active_exposures,
)
from app.autotrade.currency_exposure import (
  admit_currency_group,
  release_currency_slot,
)
from app.autotrade.group_exposure import (
  EXPOSURE_UNKNOWN,
  IncomingGroup,
  RESERVATION_UNAVAILABLE,
  admit_group,
  planned_plan_risk,
  release_group_slot,
)
from app.autotrade.entry_overlap import (
  ReservationUnavailable,
  release_entry_zone,
  reserve_entry_zone,
)
from app.autotrade.risk_leg import load_account_equity
from app.autotrade.units import effective_units, live_pip_value_per_lot
from app.autotrade import scalp_outcome
from app.autotrade import live_gate
from app.autotrade import confirmed_entry
from app.autotrade import reaction_freshness
from app.autotrade import sl60_observability
from app.autotrade import swing_cards, swing_lane
from app.autotrade.strategy_catalog import exposure_lane
from app.autotrade.swing_config import swing_settings
from app.autotrade.strategy_match import (
  StrategyMatch,
  is_single_price_match,
)
from app.autotrade.strategy_taxonomy import (
  is_m1_scalp_match,
  is_m1_scalp_strategy,
  is_reaction_strategy,
  is_scalp_strategy,
  is_technique_or_confluence,
  match_bypasses_opposing_structure,
)
from app.autotrade.structural_target_room import (
  assess_executable_room,
  barrier_log_summary,
  describe_blocking_barrier,
  evaluate_structural_target_room,
  filter_shared_boundary_opposing_entries,
  zone_proximal_room_reference,
)
from app.autotrade.execution_confirmation import (
  EXPIRED as CONFIRMATION_EXPIRED,
  IMMEDIATE_CONFIRMATION,
  IN_ZONE_WAITING_M1,
  INVALIDATED as CONFIRMATION_INVALIDATED,
  M1_RETEST,
  M5_AUTHORITATIVE,
  PUBLISHED as CONFIRMATION_PUBLISHED,
  TRIGGER_PRICE_LEFT_ZONE,
  TRIGGER_READY,
  WAITING_RETEST,
  ExecutionConfirmation,
  ExecutionConfirmationState,
  GO_AUTHORITATIVE,
  confirmation_policy_for,
  deterministic_episode_id,
  executable_quote_in_zone,
  load_execution_confirmation,
  new_state,
  parse_bar_timestamp,
  save_execution_confirmation,
  scalp_effective_chase_pips,
  scalp_stop_headroom_pips,
  scalp_zone_access,
)
from app.autotrade.multi_match import (
  deserialize_matches,
  select_primary,
  serialize_matches,
  strategy_matches_key,
)
from app.autotrade.lifecycle import emit_lifecycle, increment_metric
from app.autotrade.setup_lifecycle import (
  ARMED,
  CANCELLED,
  CONFIRMED,
  CONSUMED,
  EXPIRED,
  INVALIDATED,
  PLAN_BUILT,
  PLAN_PUBLISHED,
  TERMINAL_STATES,
  SetupLifecycleError,
  claim_active_thesis,
  is_publishable_setup_state,
  load_setup,
  normalize_setup_state,
  release_active_thesis,
  transition_setup,
)
from app.autotrade.trade_plan import TradePlanError
from app.autotrade.trade_plan_builder import (
  TradePlanBuildRejected,
  build_trade_plan_from_strategy_match,
)
from app.autotrade.trade_plan_stream import (
  plan_key,
  publish_trade_plan,
  read_plan_state,
)
from app.autotrade.route_outcome import record_route_outcome, route_outcome_key
from app.autotrade.setup_card import save_forming_card_status
from app.autotrade.reaction_identity import (
  ACTIVE_THESIS_STATES,
  dump_claim,
  mapped_group_id,
  parse_thesis_claim,
  thesis_claim_key,
)
from app.autotrade.range_context import WORKER_SNAPSHOT_TTL_SECONDS
from app.core.config import runtime_config
from app.runtime.price_identity import price_token
from app.persistence.store import event_in_window, nearest_currency_event, record_plan_snapshot
from app.autotrade.plan_snapshot import build_plan_snapshot
from app.marketdata.ohlc import RedisOHLCSource, window_for_timeframe


log = logging.getLogger(__name__)

EXECUTION_TIMEFRAME = "M1"
CONTEXT_TIMEFRAMES = ("M5", "M15", "H1")
# Matches trend.py's own HTF-bias definition (classify_regime uses M15 too).
_HTF_TIMEFRAME = "M15"

# Injected at composition root (main/delivery). Worker must never import
# app.bot.client — architecture-guard regression enforces this.
FormingCardEditFn = Callable[[int, int, str], Awaitable[Any]]
_forming_card_edit_fn: FormingCardEditFn | None = None


def configure_forming_card_edit_fn(edit_fn: FormingCardEditFn | None) -> None:
  """Wire Telegram forming-card edits without importing bot.client here."""
  global _forming_card_edit_fn
  _forming_card_edit_fn = edit_fn


@dataclass(frozen=True)
class AutoTradeSpot:
  price: float
  ts: int
  fresh: bool
  bid: float | None = None
  ask: float | None = None

  def executable_price(self, direction: str) -> float:
    if direction.upper() == "BUY" and self.ask is not None:
      return self.ask
    if direction.upper() == "SELL" and self.bid is not None:
      return self.bid
    return self.price


_ACTIVE_V8_PLAN_STATES = frozenset({
  "published",
  "received",
  "armed",
  "submitted",
  "filled",
  "managing",
  "completed",
})
_TERMINAL_V8_PLAN_STATES = frozenset({
  "rejected",
  "cancelled",
  "expired",
})
_POST_PUBLICATION_SETUP_STATES = frozenset({
  PLAN_PUBLISHED,
  ARMED,
  CONSUMED,
})


@dataclass(frozen=True)
class ExistingV8State:
  plan_id: str
  setup_state: str | None
  plan_state: str | None
  plan_exists: bool
  already_published: bool
  already_terminal: bool
  owner_matches: bool


async def resolve_existing_v8_state(
  client: Any,
  match: StrategyMatch,
  *,
  cycle_id: str | None = None,
) -> ExistingV8State:
  """Resolve one setup's durable TradePlan truth before any dynamic preflight."""
  plan_id = _v8_plan_id(match)
  setup = await load_setup(client, match.match_id)
  plan_state = await read_plan_state(client, plan_id)
  plan_exists = bool(await client.exists(plan_key(plan_id)))
  owner_matches = False
  if cycle_id:
    raw_owner = await client.get(
      autonomous_cycle_owner_key(match.symbol, cycle_id)
    )
    if raw_owner is not None:
      text = (
        raw_owner.decode()
        if isinstance(raw_owner, bytes)
        else str(raw_owner)
      )
      try:
        owner = json.loads(text)
      except (TypeError, ValueError, json.JSONDecodeError):
        owner = {"intent_id": text}
      owner_matches = bool(
        isinstance(owner, dict)
        and (
          owner.get("plan_id") == plan_id
          or owner.get("setup_id") == match.match_id
          or owner.get("intent_id") == f"strategy:{match.match_id}"
        )
      )
  setup_state = None if setup is None else setup.state
  already_published = bool(
    setup_state in _POST_PUBLICATION_SETUP_STATES
    or plan_state in _ACTIVE_V8_PLAN_STATES
    or (
      setup_state == PLAN_BUILT
      and (plan_exists or plan_state is not None)
    )
  )
  return ExistingV8State(
    plan_id=plan_id,
    setup_state=setup_state,
    plan_state=plan_state,
    plan_exists=plan_exists,
    already_published=already_published,
    already_terminal=bool(
      setup_state in TERMINAL_STATES
      or plan_state in _TERMINAL_V8_PLAN_STATES
      or plan_state == "completed"
    ),
    owner_matches=owner_matches,
  )


def terminal_state_for_preflight_failure(
  current_state: str,
) -> str | None:
  """Map a preflight failure without allowing post-plan invalidation."""
  if current_state == PLAN_BUILT:
    return CANCELLED
  if current_state in _POST_PUBLICATION_SETUP_STATES:
    return None
  if current_state in TERMINAL_STATES:
    return None
  return INVALIDATED


def parse_cycle_owner_intent_id(raw: Any) -> str | None:
  """P1-5: extract intent_id from a publish_ranked_cycle owner record.

  publish_ranked_cycle stores the cycle owner as a JSON object
  ({symbol, cycle_id, intent_id, setup_id, plan_id, published_at}) - the
  raw JSON blob itself is never a valid winner_intent_id. A legacy or
  malformed value (predating the JSON payload, or a decode failure) falls
  back to the raw text unchanged, so any old data already written stays
  readable rather than becoming None.
  """
  if raw is None:
    return None
  text = raw.decode() if isinstance(raw, bytes) else str(raw)
  try:
    payload = json.loads(text)
  except (TypeError, ValueError, json.JSONDecodeError):
    return text
  if isinstance(payload, dict) and payload.get("intent_id"):
    return str(payload["intent_id"])
  return text


def _executable_spot_price(spot: Any, direction: str) -> float:
  """Return the side-aware quote while tolerating legacy test snapshots."""
  resolver = getattr(spot, "executable_price", None)
  if callable(resolver):
    return float(resolver(direction))
  quote = (
    getattr(spot, "ask", None)
    if direction.upper() == "BUY"
    else getattr(spot, "bid", None)
  )
  return float(spot.price if quote is None else quote)


@dataclass(frozen=True)
class PrivateRouteIdentity:
  symbol: str
  match_id: str
  strategy: str
  family: str
  direction: str
  structural_source: str
  structural_zone_id: str
  issued_at: int
  expires_at: int
  current_price: float | None
  entry_low: float | None
  entry_high: float | None


def _collect_fixed_rr_metric_sink(
  bucket: list[tuple[str, str, dict[str, str]]],
):
  """Sync sink that records fixed_rr room-rejection counters for later await."""
  def _sink(name: str, symbol: str, dimensions: dict[str, str]) -> None:
    bucket.append((name, symbol, dict(dimensions)))
  return _sink


_STOP_CONTRACT_FIELDS = (
  "planned_stop_entry_price",
  "planned_stop_price",
  "planned_stop_distance",
  "planned_stop_pips",
  "planned_stop_raw_price",
  "planned_stop_clamped",
  "stop_source",
  "stop_plan_version",
  "planned_base_stop_price",
  "planned_base_stop_pips",
  "planned_final_stop_price",
  "planned_final_stop_distance",
  "planned_final_stop_pips",
  "stop_adjustment",
  "stop_adjustment_zone_id",
  "stop_adjustment_zone_low",
  "stop_adjustment_zone_high",
  # Entry plan: the route and entry the stop above was priced against. The
  # executor rejects route drift and material entry drift before submitting.
  "planned_execution_route",
  "planned_market_immediate",
  "planned_entry_price",
  "planned_leg_entry_prices",
  "entry_plan_version",
)


def _symbols() -> set[str]:
  # rollout=live is the go-live switch; do not require a second CSV edit.
  live = {item.upper() for item in live_instruments(runtime_config)}
  if live:
    return live
  return {item.upper() for item in enabled_instruments(runtime_config)}


def _parse_bar_event(data: object) -> tuple[str, str, str] | None:
  text = data.decode() if isinstance(data, bytes) else str(data)
  parts = text.strip().split(":")
  if len(parts) < 3:
    return None
  return parts[0].upper(), parts[1].upper(), ":".join(parts[2:])


async def _load_frames(
  source: RedisOHLCSource,
  symbol: str,
  *,
  window: int | None = None,
  timeframes: tuple[str, ...] | None = None,
) -> dict[str, Any]:
  frames: dict[str, Any] = {}
  for timeframe in timeframes or (EXECUTION_TIMEFRAME, *CONTEXT_TIMEFRAMES):
    count = (
      max(50, int(window)) if window is not None
      else window_for_timeframe(timeframe)
    )
    frame = await source.window(symbol, timeframe, count)
    if not frame.empty:
      frames[timeframe] = frame
  return frames


async def _load_spot(client: Any, symbol: str) -> AutoTradeSpot | None:
  raw = await client.get(f"price:{symbol.upper()}:spot")
  if raw is None:
    return None
  text = raw.decode() if isinstance(raw, bytes) else str(raw)
  try:
    payload = json.loads(text)
    bid = float(payload["bid"])
    ask = float(payload["ask"])
    ts = int(payload["ts"])
  except (KeyError, TypeError, ValueError, json.JSONDecodeError):
    return None
  price = (bid + ask) / 2
  if not math.isfinite(price) or price <= 0:
    return None
  now = int(datetime.now(timezone.utc).timestamp())
  return AutoTradeSpot(
    price=price,
    ts=ts,
    fresh=0 <= now - ts <= max(
      1, runtime_config.analysis.spot.maximum_age_seconds,
    ),
    bid=bid,
    ask=ask,
  )


async def _load_strategy_matches(
  client: Any,
  symbol: str,
) -> list[StrategyMatch]:
  if not runtime_config.auto_algo.strategy_match_enabled:
    return []
  raw = await client.get(strategy_matches_key(symbol))
  matches = deserialize_matches(raw)
  now = int(datetime.now(timezone.utc).timestamp())
  for match in matches:
    if match.symbol != symbol.upper():
      await record_route_outcome(
        client,
        match,
        stage="mode_check",
        status="blocked",
        reason_code="symbol_mismatch",
        message=f"match symbol {match.symbol} does not match {symbol.upper()}",
        retained=False,
        publish_status=False,
      )
    elif now > match.expires_at:
      await record_route_outcome(
        client,
        match,
        stage="scanner",
        status="expired",
        reason_code="match_expired",
        message="StrategyMatch expired before execution",
        retained=False,
        publish_status=False,
      )
  active = [
    match for match in matches
    if match.symbol == symbol.upper() and now <= match.expires_at
  ]
  if len(active) != len(matches):
    if active:
      from app.autotrade.multi_match import serialize_matches
      await client.set(
        strategy_matches_key(symbol),
        serialize_matches(active),
        ex=max(60, max(item.expires_at for item in active) - now),
      )
    else:
      await client.delete(strategy_matches_key(symbol))
  return active


async def _consume_strategy_match(
  client: Any,
  symbol: str,
  match: StrategyMatch,
) -> None:
  """Remove exactly one terminal/published match without touching siblings."""
  multi_key = strategy_matches_key(symbol)
  matches = deserialize_matches(await client.get(multi_key))
  kept = [item for item in matches if item.match_id != match.match_id]
  if len(kept) != len(matches):
    if kept:
      now = int(datetime.now(timezone.utc).timestamp())
      await client.set(
        multi_key,
        serialize_matches(kept),
        ex=max(60, max(item.expires_at for item in kept) - now),
      )
    else:
      await client.delete(multi_key)


_MIN_COUNTER_BIAS_TARGET_PIPS = 15


async def _record_gate_reject(client: Any, symbol: str, condition: str) -> None:
  try:
    await client.hincrby(
      f"auto_trade:gate_reject:{symbol.upper()}:{condition}",
      "count",
      1,
    )
  except Exception:
    log.exception(
      "gate-reject counter failed symbol=%s condition=%s", symbol, condition,
    )


def _group_id(*parts: object) -> str:
  raw = "|".join(str(part) for part in parts if part is not None)
  return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# _intent_freshness / _band_distance_pips live in app.autotrade.execution_intent, the one
# place a routed match becomes an ExecutionIntent (shared with the offline evaluation).


def _strategy_group_id(match: StrategyMatch, *, thesis_cycle: int = 1) -> str:
  if match.thesis_id and (
    match.reaction_id
    or match.strategy_mode == "mapped_zone_reaction"
  ):
    return mapped_group_id(
      symbol=match.symbol,
      strategy_family=match.family or "mapped_zone",
      direction=match.direction,
      thesis_id=match.thesis_id,
      thesis_cycle=thesis_cycle,
    )
  if match.reaction_id:
    return mapped_group_id(
      symbol=match.symbol,
      strategy_family=match.family or "mapped_zone",
      direction=match.direction,
      thesis_id="",
      reaction_id=match.reaction_id,
    )
  structural_key = (
    match.range_id
    or match.structural_zone_id
    or match.zone_id
    or (
      f"{price_token(match.key_level, pip_size=units.pip_size(match.symbol))}:"
      f"{price_token(match.entry_low, pip_size=units.pip_size(match.symbol))}:"
      f"{price_token(match.entry_high, pip_size=units.pip_size(match.symbol))}"
    )
  )
  return _group_id(
    match.symbol,
    match.family or match.strategy,
    match.direction,
    structural_key,
  )


def _thesis_lock_enabled() -> bool:
  return bool(runtime_config.execution.mapped_zone.thesis_lock_enabled)


async def _load_thesis_claim(client: Any, thesis_id: str | None) -> dict[str, Any] | None:
  if not thesis_id:
    return None
  return parse_thesis_claim(await client.get(thesis_claim_key(thesis_id)))


async def _save_thesis_claim(client: Any, thesis_id: str, payload: dict[str, Any]) -> None:
  await client.set(thesis_claim_key(thesis_id), dump_claim(payload))


async def _mark_thesis_terminal_waiting_exit(
  client: Any,
  *,
  thesis_id: str | None,
  reaction_id: str | None = None,
) -> None:
  if not thesis_id or not _thesis_lock_enabled():
    return
  claim = await _load_thesis_claim(client, thesis_id)
  if claim is None:
    return
  now = int(datetime.now(timezone.utc).timestamp())
  claim["state"] = "terminal_waiting_exit"
  claim["terminal_at"] = now
  claim["rearm_ready"] = False
  claim["outside_bar_count"] = 0
  claim["first_outside_bar_ts"] = None
  claim["latest_outside_bar_ts"] = None
  claim["reentry_bar_ts"] = None
  claim["exit_detected_at"] = None
  if reaction_id:
    claim["active_reaction_id"] = reaction_id
  await _save_thesis_claim(client, thesis_id, claim)
  await increment_metric(client, "mapped_thesis_terminal", symbol=claim.get("symbol"))


def _strategy_mode_enabled(match: StrategyMatch) -> bool:
  from app.autotrade.strategy_catalog import strategy_mode_enabled

  return strategy_mode_enabled(match.strategy, runtime_config)


def _instrument_currencies(symbol: str) -> tuple[str, str] | None:
  """Split a 6-letter FX pair like 'GBPJPY' into ('GBP', 'JPY').

  None for anything that isn't a two-fiat-currency pair (XAU and friends),
  so the event-cluster guard below safely no-ops for them.
  """
  upper = symbol.upper()
  if len(upper) != 6 or not upper.isalpha():
    return None
  first, second = upper[:3], upper[3:]
  return None if first == second else (first, second)


async def _event_cluster_guard(symbol: str, now: int) -> dict | None:
  """Widened news guard for a compounding event cluster.

  2026 GBP/JPY dig: a BoE data print and a BoJ policy statement landing in
  the same 48h window compounds volatility rather than adding it -- the
  single-event news_guard_minutes window (30m by default) is far too
  narrow to cover that. When both of this instrument's constituent
  currencies have a high-impact event within event_cluster_span_hours of
  each other, apply the wider event_cluster_guard_minutes window around
  whichever event is nearer to `now` instead. Off by default
  (event_cluster_guard_enabled); currently only turned on for GBPJPY.
  """
  gates = runtime_config.auto_algo.actionability.gates
  if not gates.event_cluster_guard_enabled:
    return None
  currencies = _instrument_currencies(symbol)
  if currencies is None:
    return None
  span = max(1, gates.event_cluster_span_hours) * 3600
  first_currency, second_currency = currencies
  first_event = await nearest_currency_event(
    first_currency, now - span, now + span, now,
  )
  second_event = await nearest_currency_event(
    second_currency, now - span, now + span, now,
  )
  if first_event is None or second_event is None:
    return None
  nearer = min(
    (first_event, second_event),
    key=lambda event: abs(int(event["ts_utc"]) - now),
  )
  guard_window = max(0, gates.event_cluster_guard_minutes) * 60
  if abs(int(nearer["ts_utc"]) - now) > guard_window:
    return None
  return nearer


async def _news_guard_hit(symbol: str, now: int) -> dict | None:
  """The normal single-event news guard, widened by an event-cluster hit."""
  cluster_hit = await _event_cluster_guard(symbol, now)
  if cluster_hit is not None:
    return cluster_hit
  return await event_in_window(
    now, max(0, runtime_config.auto_algo.actionability.gates.news_guard_minutes) * 60,
  )


def _v8_plan_id(match: StrategyMatch) -> str:
  return f"v8:{match.match_id}"


async def _scalp_outcome(
  client: Any, match: StrategyMatch, terminal: str, reason: str | None = None,
) -> None:
  """One terminal outcome for a scalp-lane Go match (log line + counter; other lanes ignored)."""
  from app.autotrade.go_opportunity_policy import opportunity_id_for_match_id

  await scalp_outcome.record_scalp_outcome(
    client, strategy=match.strategy, opportunity_id=opportunity_id_for_match_id(match.match_id),
    terminal=terminal, reason=reason, started_at=getattr(match, "issued_at", None),
    symbol=str(getattr(match, "symbol", "XAU") or "XAU"),
  )


async def _record_v8_build_rejected(
  client: Any,
  symbol: str,
  match: StrategyMatch,
  reason_code: str,
  message: str,
  measured: dict[str, Any],
) -> None:
  """Hard TradePlan reject: metric + terminalize setup so it does not keep watching."""
  await _scalp_outcome(client, match, scalp_outcome.ADMISSION_REJECTED, reason_code)
  barrier_detail = (measured or {}).get("opposing_barrier")
  log.info(
    "v8 build rejected symbol=%s setup_id=%s reason=%s message=%s%s",
    symbol, match.match_id, reason_code, message,
    f" {barrier_log_summary(barrier_detail)}" if isinstance(barrier_detail, dict) else "",
  )
  await _record_gate_reject(client, symbol, f"v8_{reason_code}")
  stale_reaction = reason_code == reaction_freshness.REACTION_STALE
  terminal_state = (
    EXPIRED
    if reason_code == "policy_reward_risk_insufficient" or stale_reaction
    else INVALIDATED
  )
  lifecycle_reason = (
    reaction_freshness.REACTION_STALE
    if stale_reaction
    else "confirmation_expired"
    if terminal_state == EXPIRED
    else f"v8_{reason_code}"
  )
  if stale_reaction:
    await increment_metric(
      client, reaction_freshness.METRIC, symbol=symbol,
      dimensions={"strategy": scalp_outcome.strategy_key(match.strategy), "stage": "publish"},
    )
  setup_id = match.match_id
  try:
    await transition_setup(
      client,
      setup_id,
      terminal_state,
      reason_code=lifecycle_reason,
    )
  except SetupLifecycleError:
    log.exception(
      "v8 setup could not terminalize after build rejection "
      "symbol=%s setup_id=%s reason=%s",
      symbol,
      setup_id,
      reason_code,
    )
  await emit_lifecycle(
    client,
    terminal_state,
    symbol=symbol,
    match_id=setup_id,
    correlation_id=setup_id,
    timeframe=match.source_tf,
    reason_code=lifecycle_reason,
    message=message,
    measured=measured,
    publish_status=True,
  )
  await emit_lifecycle(
    client,
    "rejected",
    symbol=symbol,
    correlation_id=match.match_id,
    timeframe=match.source_tf,
    reason_code=reason_code,
    message=message,
    measured=measured,
  )
  await _consume_strategy_match(client, symbol, match)
  await record_route_outcome(
    client,
    match,
    stage="publication",
    status="blocked",
    reason_code=reason_code,
    message=message,
    measured={
      "setup_id": setup_id,
      "match_id": setup_id,
      **dict(measured or {}),
    },
    retained=False,
    publish_status=False,
  )
  stop_detail = measured.get("stop_reject_detail")
  stop_zone = None
  zone_low = measured.get("stop_side_opposing_zone_low")
  zone_high = measured.get("stop_side_opposing_zone_high")
  if zone_low is not None and zone_high is not None:
    stop_zone = f"{zone_low}-{zone_high}"
  log.info(
    "v8 plan build rejected symbol=%s match_id=%s reason=%s message=%s "
    "stop_detail=%s base_stop=%s pushed_stop=%s stop_zone=%s "
    "max_pips=%s over_envelope_pips=%s terminal=%s",
    symbol,
    match.match_id[:12],
    reason_code,
    message,
    stop_detail,
    measured.get("planned_base_stop_price"),
    measured.get("planned_pushed_stop_price"),
    stop_zone,
    measured.get("stop_max_envelope_pips"),
    measured.get("pushed_over_envelope_pips"),
    terminal_state,
  )


async def _emit_setup_card_status(
  client: Any,
  match: StrategyMatch,
  *,
  status_line: str,
  reason_code: str,
  message: str,
  measured: dict[str, Any] | None = None,
) -> None:
  await save_forming_card_status(
    client,
    match.match_id,
    status_line,
  )
  await emit_lifecycle(
    client,
    "setup_status",
    symbol=match.symbol,
    correlation_id=match.match_id,
    match_id=match.match_id,
    strategy=match.strategy,
    strategy_family=match.family,
    direction=match.direction,
    timeframe=match.source_tf,
    reason_code=reason_code,
    message=message,
    measured={
      "status_line": status_line,
      "setup_id": match.match_id,
      "match_id": match.match_id,
      "scanner_event_ts": match.event_ts,
      "entry_low": match.entry_low,
      "entry_high": match.entry_high,
      "market_map_id": (
        ""
        if match.execution_eligibility is None
        else match.execution_eligibility.market_map_id
      ),
      **(measured or {}),
    },
    publish_status=True,
  )


async def _expire_stale_reaction(
  client: Any,
  symbol: str,
  match: StrategyMatch,
  policy: Any,
  evidence: Any,
  now_ts: int,
) -> None:
  """F1: end a setup whose confirmed reaction is too old to enter. A later confirmation of the same structure is a new setup and may trade."""
  setup_id = match.match_id
  age_minutes = reaction_freshness.age_seconds(match, now_ts) // 60
  message = f"expired: reaction stale ({age_minutes} min)"
  try:
    await transition_setup(client, setup_id, EXPIRED, reason_code=reaction_freshness.REACTION_STALE)
  except SetupLifecycleError:
    log.exception("v8 setup could not expire symbol=%s setup_id=%s", symbol, setup_id)
    return
  if policy.m5_authoritative_contract:
    await _persist_v8_confirmation_phase(
      client,
      symbol,
      match,
      new_state(setup_id, CONFIRMATION_EXPIRED, now=now_ts),
      reason_code=reaction_freshness.REACTION_STALE,
      message=message,
      evidence=evidence,
      status="expired",
    )
  await _emit_setup_card_status(
    client,
    match,
    status_line=f"⌛ <b>PLAN EXPIRED</b> · reaction stale ({age_minutes} min)",
    reason_code=reaction_freshness.REACTION_STALE,
    message=message,
  )
  await emit_lifecycle(
    client,
    EXPIRED,
    symbol=symbol,
    match_id=setup_id,
    correlation_id=setup_id,
    timeframe=match.source_tf,
    reason_code=reaction_freshness.REACTION_STALE,
    message=message,
    publish_status=True,
  )
  # No claim is normally held before publication; releasing is a no-op then and covers an interrupted publication.
  await release_active_thesis(client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id)
  await _consume_strategy_match(client, symbol, match)
  await increment_metric(
    client, reaction_freshness.METRIC, symbol=symbol,
    dimensions={"strategy": scalp_outcome.strategy_key(match.strategy), "stage": "waiting"},
  )


async def _persist_v8_confirmation_phase(
  client: Any,
  symbol: str,
  match: StrategyMatch,
  state: ExecutionConfirmationState,
  *,
  reason_code: str,
  message: str,
  evidence: Any | None,
  metric: str | None = None,
  status: str = "waiting",
) -> None:
  await save_execution_confirmation(
    client,
    state,
    expires_at=match.expires_at,
  )
  if metric is not None:
    await increment_metric(client, metric, symbol=symbol)
  measured = {
    "setup_id": match.match_id,
    "match_id": match.match_id,
    "phase": state.phase,
    "episode_id": state.episode_id,
    "confirmation_source": state.trigger_source,
    "trigger_bar_ts": state.trigger_bar_ts,
    "last_evaluated_m1_ts": state.last_evaluated_m1_ts,
    "zone_entered_at": state.zone_entered_at,
    "zone_exited_at": state.zone_exited_at,
    "zone_low": match.entry_low,
    "zone_high": match.entry_high,
  }
  if evidence is not None:
    measured.update({
      "executable_quote": evidence.executable_quote,
      "quote_side": evidence.quote_side,
      "quote_inside_zone": evidence.inside,
      "distance_to_zone": evidence.distance_to_zone,
      "distance_pips": evidence.distance_pips,
      "tolerance_price": evidence.tolerance_price,
    })
  await record_route_outcome(
    client,
    match,
    stage="preflight",
    status=status,
    reason_code=reason_code,
    message=message,
    measured=measured,
    retained=status != "candidate_published",
    publication_reason_code=(
      reason_code if status == "candidate_published" else None
    ),
    publish_status=False,
  )
  if state.phase in {CONFIRMATION_EXPIRED, CONFIRMATION_INVALIDATED}:
    pass
  elif state.phase in {WAITING_RETEST, TRIGGER_PRICE_LEFT_ZONE}:
    await _emit_setup_card_status(
      client,
      match,
      status_line=(
        "🟠 <b>WAITING RETEST</b> · executable quote is outside "
        "the confirmed entry zone"
      ),
      reason_code=reason_code,
      message=message,
      measured=measured,
    )
  elif state.phase == CONFIRMATION_PUBLISHED:
    # Standalone PLAN PUBLISHED status removed — root card already owns the
    # published state via lifecycle/edit path.
    pass
  else:
    # PREFLIGHT lifecycle card status removed from the architecture.
    pass
  log.info(
    "v8 execution confirmation symbol=%s setup_id=%s match_id=%s "
    "direction=%s phase=%s executable_quote=%s quote_side=%s "
    "zone_low=%.5f zone_high=%.5f episode_id=%s "
    "confirmation_source=%s trigger_bar_ts=%s last_evaluated_m1_ts=%s "
    "reason_code=%s",
    symbol,
    match.match_id,
    match.match_id,
    match.direction,
    state.phase,
    None if evidence is None else evidence.executable_quote,
    None if evidence is None else evidence.quote_side,
    match.entry_low,
    match.entry_high,
    state.episode_id,
    state.trigger_source,
    state.trigger_bar_ts,
    state.last_evaluated_m1_ts,
    reason_code,
  )


async def _choch_entry_executable(client: Any, match: StrategyMatch, spot: AutoTradeSpot, symbol: str, inst: Any) -> bool | None:
  """PR-Q2: whether a setup routed to the CHoCH entry can be entered now; None for any other match. Reads only: the outcome is recorded by ``_choch_trigger``."""
  variant = confirmed_entry.variant_of(match, inst)
  if variant not in confirmed_entry.CHOCH_VARIANTS:
    return None
  try:
    step = await confirmed_entry.advance(
      client, symbol, match, variant, inst, pip=units.pip_size(symbol), quote=float(_executable_spot_price(spot, match.direction)),
      now=int(datetime.now(timezone.utc).timestamp()),
    )
  except (confirmed_entry.ConfirmedEntryConfigError, TypeError, ValueError):
    return False
  return step.outcome == confirmed_entry.ENTERED


def _execution_quote_access(
  match: StrategyMatch,
  spot: AutoTradeSpot | None,
  symbol: str,
  inst: Any,
) -> tuple[Any, bool]:
  """Whether the side-aware executable quote may act on ``match`` right now.

  Returns ``(evidence, execution_eligible)``: the quote-versus-entry-zone
  evidence and whether it authorizes entry - quote inside the raw entry zone
  plus the configured contract tolerance, or, for scalp families, within their
  own chase allowance. The one definition shared by the plan builder and by
  arbitration, so "can execute now" can never mean two different things.
  """
  pip_size = units.pip_size(symbol)
  if is_single_price_match(match):
    # TL-LIVE-2: a one-price entry has no zone to wait for the quote to enter. It is a resting limit at the projected line, published at once; whether the quote has
    # already left the line (never chased), the projection is stale, or the limit is not on a valid broker side is decided by the execution policy and the limit-side
    # gate, each with its own recorded reason. The evidence is still measured against the interaction corridor, for the record only.
    evidence = executable_quote_in_zone(
      match.direction,
      getattr(spot, "bid", None),
      getattr(spot, "ask", None),
      match.interaction_low if match.interaction_low is not None else match.entry_low,
      match.interaction_high if match.interaction_high is not None else match.entry_high,
      max(0.0, float(inst.execution.entry.contract_tolerance_pips) * pip_size),
      pip_size=pip_size,
    )
    return evidence, True
  evidence = executable_quote_in_zone(
    match.direction,
    getattr(spot, "bid", None),
    getattr(spot, "ask", None),
    match.entry_low,
    match.entry_high,
    max(
      0.0,
      float(inst.execution.entry.contract_tolerance_pips) * pip_size,
    ),
    pip_size=pip_size,
  )
  # Scalping / range-scalp activation already allows trade-direction chase within
  # maximum_chase_pips. V8 used to require quote-inside only
  # (execution_eligible = evidence.inside), so chase activations were parked
  # as waiting_retest_entry_zone until price returned — by then envelope /
  # stack / thesis often killed the plan (Aug 20 HFS gold dig). Treat chase
  # as immediately executable for those families, matching activation.
  candidate_allows_chase = is_m1_scalp_strategy(str(match.strategy)) or is_scalp_strategy(
    str(match.strategy or ""),
    strategy_mode=str(getattr(match, "strategy_mode", "") or "") or None,
  )
  if candidate_allows_chase:
    try:
      side = str(match.direction).upper()
      worst = float(match.entry_high if side == "BUY" else match.entry_low)
      stop_pips = abs(worst - float(match.structure_swing)) / pip_size
    except (TypeError, ValueError, AttributeError):
      stop_pips = None
    chase_cap = scalp_effective_chase_pips(inst, stop_pips=stop_pips)
    if is_m1_scalp_strategy(str(match.strategy)):
      # A chase lengthens the stop from the worst entry; past the scalp stop cap the plan is refused
      # (stop_exceeds_go_invalidation_envelope), so cap the chase at the headroom and wait for the retest instead.
      headroom = scalp_stop_headroom_pips(inst, stop_pips=stop_pips)
      if headroom is not None:
        chase_cap = min(chase_cap, headroom)
    scalp_access = scalp_zone_access(
      match.direction,
      getattr(spot, "bid", None),
      getattr(spot, "ask", None),
      match.entry_low,
      match.entry_high,
      max(
        0.0,
        float(inst.execution.entry.contract_tolerance_pips) * pip_size,
      ),
      pip_size=pip_size,
      maximum_chase_pips=chase_cap,
    )
    evidence = scalp_access.evidence
    execution_eligible = scalp_access.executable
  else:
    execution_eligible = evidence.inside
  return evidence, execution_eligible


async def _count_confirmed_entry(client: Any, symbol: str, match: StrategyMatch, step: confirmed_entry.Step) -> None:
  """PR-Q2: ``confirmed_entry{strategy,symbol,variant,outcome}``, and for an order the seconds from the tap bar's close (``entry_wait_seconds``, summed). Never blocks."""
  try:
    await increment_metric(
      client, confirmed_entry.METRIC, symbol=symbol,
      dimensions={"strategy": confirmed_entry.catalog_id(match), "symbol": symbol.upper(), "variant": step.variant, "outcome": step.outcome},
    )
    if step.outcome == confirmed_entry.ENTERED:
      waited = max(0, int(datetime.now(timezone.utc).timestamp()) - step.tap_close)
      await client.hincrby(f"auto_trade:metrics:{symbol.upper()}", confirmed_entry.WAIT_METRIC, waited)
  except Exception:
    log.exception("confirmed entry metric failed symbol=%s setup_id=%s", symbol, match.match_id)


async def _choch_trigger(
  client: Any,
  symbol: str,
  match: StrategyMatch,
  spot: AutoTradeSpot,
  variant: str,
  inst: Any,
  evidence: Any,
  now_ts: int,
) -> tuple[ExecutionConfirmation, confirmed_entry.Step] | None:
  """PR-Q2: has this setup's lower-timeframe CHoCH triggered? None while it waits (IN_ZONE_WAITING_M1) and when the setup ended here."""
  setup_id = match.match_id
  try:
    step = await confirmed_entry.advance(
      client, symbol, match, variant, inst, pip=units.pip_size(symbol), quote=float(_executable_spot_price(spot, match.direction)), now=now_ts,
    )
  except (confirmed_entry.ConfirmedEntryConfigError, TypeError, ValueError) as exc:
    await _record_v8_build_rejected(client, symbol, match, "confirmed_entry_unavailable", str(exc), {})
    return None
  episode_id = deterministic_episode_id(setup_id, match.direction, match.entry_low, match.entry_high, step.tap_ts)
  if step.outcome == confirmed_entry.WAITING:
    waiting_for = f"an {step.ltf} change of character out of the zone" if step.tap_ts else "the zone to be tapped"
    await _persist_v8_confirmation_phase(
      client, symbol, match,
      new_state(
        setup_id, IN_ZONE_WAITING_M1, now=now_ts, episode_id=episode_id, zone_entered_at=step.tap_ts or None,
        last_evaluated_m1_ts=step.verdict.last_bar_ts,
      ),
      reason_code=confirmed_entry.WAITING_REASON,
      message=f"waiting for {waiting_for}",
      evidence=evidence,
      status="waiting",
    )
    return None
  if step.outcome in confirmed_entry.TERMINAL_OUTCOMES:
    await _count_confirmed_entry(client, symbol, match, step)
    expired = step.outcome in confirmed_entry.EXPIRY_OUTCOMES
    state = EXPIRED if expired else INVALIDATED
    message = {
      confirmed_entry.EXPIRED_NO_CHOCH: f"no {step.ltf} change of character in time after the tap",
      confirmed_entry.EXPIRED_NO_TAP: "the zone was not tapped in time",
      confirmed_entry.OUTSIDE_SETUP: f"the {step.ltf} change of character did not start inside the setup",
      confirmed_entry.TOO_WIDE: f"the {step.ltf} change of character closed too far from its reaction for the stop",
      confirmed_entry.SETUP_FAILED: f"an {step.ltf} bar closed beyond the invalidation before any change of character",
    }[step.outcome]
    try:
      await transition_setup(client, setup_id, state, reason_code=step.outcome)
    except SetupLifecycleError:
      log.exception("v8 setup could not end symbol=%s setup_id=%s reason=%s", symbol, setup_id, step.outcome)
    await _persist_v8_confirmation_phase(
      client, symbol, match,
      new_state(setup_id, CONFIRMATION_EXPIRED if expired else CONFIRMATION_INVALIDATED, now=now_ts, episode_id=episode_id),
      reason_code=step.outcome, message=message, evidence=evidence, status="expired" if expired else "blocked",
    )
    await emit_lifecycle(
      client, state, symbol=symbol, match_id=setup_id, correlation_id=setup_id, timeframe=match.source_tf,
      reason_code=step.outcome, message=message, publish_status=True,
    )
    return None
  source = f"{confirmed_entry.CONFIRMATION_SOURCE_PREFIX}{step.ltf.lower()}"
  bar_ts = int(step.verdict.bar_ts)
  await _persist_v8_confirmation_phase(
    client, symbol, match,
    new_state(
      setup_id, TRIGGER_READY, now=now_ts, episode_id=episode_id, zone_entered_at=step.tap_ts, last_evaluated_m1_ts=bar_ts,
      trigger_bar_ts=bar_ts, trigger_pattern="ltf_choch", trigger_source=source, trigger_consumed=True,
    ),
    reason_code="ltf_choch_triggered",
    message=f"{step.ltf} change of character out of the zone; entry at the market",
    evidence=evidence,
    status="checking",
  )
  confirmation = ExecutionConfirmation(
    source=source, pattern="ltf_choch", bar_ts=bar_ts, wick_extreme=None, zone_episode_id=episode_id,
    message=f"{step.ltf} change of character out of the zone; entry at the market",
  )
  return confirmation, step


async def _publish_trade_plan_v8(
  client: Any,
  symbol: str,
  spot: AutoTradeSpot | None,
  match: StrategyMatch,
  *,
  regime: str | None = None,
  frames: dict[str, Any] | None = None,
) -> str | None:
  """Build and publish a TradePlan V8 from an already-CONFIRMED match.

  A Go-origin match carries its complete technical thesis;
  Python does not run opposing-barrier, overlap, HTF, cooldown, target-room,
  or stop-rewrite logic against it. _adapt_counter_bias_target is deliberately
  NOT called here.

  A formed setup may continue through final preflight only while the
  side-aware executable quote is inside the scanner's raw entry zone plus
  the configured spread tolerance. Outside setups persist WAITING_RETEST
  until price returns. A fresh M1 pattern can refine timing and stop
  anchoring, but distance outside the entry contract never authorizes entry.

  Returns the published plan_id, or None if not published (still outside the
  entry contract, thesis/zone already claimed by another setup, or a
  guard/policy rejection - always recorded via _record_v8_build_rejected,
  never a bare silent return, except the ordinary retained retest wait).
  """
  existing = await resolve_existing_v8_state(client, match)
  if existing.already_terminal:
    return existing.plan_id if existing.plan_exists else None
  if existing.already_published:
    if existing.setup_state == PLAN_BUILT:
      await transition_setup(
        client,
        match.match_id,
        PLAN_PUBLISHED,
        reason_code="v8_publish_reconciled",
      )
    # No standalone PLAN PUBLISHED card status — root card owns updates.
    return existing.plan_id
  if existing.setup_state == PLAN_BUILT:
    await transition_setup(
      client,
      match.match_id,
      CANCELLED,
      reason_code="v8_plan_build_incomplete",
    )
    # No other caller reaches this branch, so nothing else will ever clear
    # the forming card for it - publish_status=True routes this through
    # delivery.py's _CARD_TERMINAL_TYPES handling (kill_setup_card), which
    # keeps worker.py itself free of any direct Telegram dependency.
    await emit_lifecycle(
      client,
      CANCELLED,
      symbol=match.symbol,
      match_id=match.match_id,
      correlation_id=match.match_id,
      timeframe=match.source_tf,
      reason_code="v8_plan_build_incomplete",
      message="TradePlan V8 build left incomplete across a restart/crash",
      publish_status=True,
    )
    return None
  # Go is the live technical source; provenance and the Go-only match filter are
  # the protection against stale non-Go state. Everything after this point is
  # execution-time quote, confirmation, risk and order validation.
  if GO_ORIGIN_TAG in match.tags:
    # Containment is re-checked here, at the only place a plan is built, so a
    # match stored before a containment change (or reaching the worker by any
    # route other than match creation) still cannot become a plan.
    contained = match_containment_reason(match)
    if contained is not None:
      await record_route_outcome(
        client,
        match,
        stage="mode_check",
        status="blocked",
        reason_code=contained,
        message="instrument observes this Go opportunity without trading it",
        retained=False,
        publish_status=False,
      )
      return None
    # A Go opportunity that was invalidated/expired leaves a cancel tombstone.
    # A match that raced the withdrawal
    # (already in this cycle's memory) must not become a fresh plan.
    withdrawn = await read_plan_cancel(client, _v8_plan_id(match))
    if withdrawn is not None:
      await record_route_outcome(
        client,
        match,
        stage="mode_check",
        status="blocked",
        reason_code="go_plan_withdrawn",
        message=f"Go-derived plan was withdrawn before publication ({withdrawn.get('source')}: {withdrawn.get('reason')})",
        measured={"withdrawn_source": withdrawn.get("source"), "withdrawn_reason": withdrawn.get("reason")},
        retained=False,
        publish_status=False,
      )
      return None
  if spot is None or not spot.fresh:
    await record_route_outcome(
      client,
      match,
      stage="spot_check",
      status="waiting",
      reason_code="stale_spot",
      message="fresh bid/ask snapshot is required for execution confirmation",
      retained=True,
      publish_status=False,
    )
    return None
  if not match.thesis_id:
    await _record_v8_build_rejected(
      client, symbol, match, "missing_stable_thesis_id",
      "match has no thesis_id - setup_lifecycle wiring did not attach one",
      {},
    )
    return None

  inst = instrument_geometry.instrument_runtime(symbol)

  setup_id = match.match_id
  setup_record = await load_setup(client, setup_id)
  if setup_record is None or not is_publishable_setup_state(setup_record.state):
    await _record_v8_build_rejected(
      client, symbol, match, "setup_not_confirmed",
      f"setup {setup_id!r} is not in a publishable state "
      f"({setup_record.state if setup_record else 'missing'})",
      {},
    )
    return None
  # Legacy ACK/ARMED Redis nodes are publishable as CONFIRMED; never write
  # those states from new code.
  if normalize_setup_state(setup_record.state) == CONFIRMED:
    setup_record = replace(setup_record, state=CONFIRMED)

  now_ts = int(datetime.now(timezone.utc).timestamp())
  quote_ts = int(getattr(spot, "ts", 0) or now_ts)
  policy = confirmation_policy_for(match)
  authoritative_source = (
    GO_AUTHORITATIVE if GO_ORIGIN_TAG in match.tags else M5_AUTHORITATIVE
  )
  pip_size = units.pip_size(symbol)
  evidence, execution_eligible = _execution_quote_access(match, spot, symbol, inst)

  if match.expires_at and now_ts >= int(match.expires_at):
    try:
      await transition_setup(
        client,
        setup_id,
        EXPIRED,
        reason_code=(
          "confirmation_expired"
          if policy.m5_authoritative_contract else "m1_trigger_expired"
        ),
      )
    except SetupLifecycleError:
      log.exception(
        "v8 setup could not expire symbol=%s setup_id=%s",
        symbol, setup_id,
      )
    if policy.m5_authoritative_contract:
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        new_state(
          setup_id,
          CONFIRMATION_EXPIRED,
          now=now_ts,
        ),
        reason_code="confirmation_expired",
        message="setup confirmation expired before execution",
        evidence=evidence,
        status="expired",
      )
    await emit_lifecycle(
      client,
      EXPIRED,
      symbol=symbol,
      match_id=setup_id,
      correlation_id=setup_id,
      timeframe=match.source_tf,
      reason_code=(
        "confirmation_expired"
        if policy.m5_authoritative_contract else "m1_trigger_expired"
      ),
      message="setup confirmation expired before execution",
      publish_status=True,
    )
    await _scalp_outcome(client, match, scalp_outcome.WAITING_RETEST_EXPIRED)
    return None

  # PR-Q2: a setup routed to the CHoCH entry has its own expiry and failure rules (app.autotrade.confirmed_entry): the F1 expiry and the quote-beyond-structure cancel
  # below are not applied while it waits.
  variant = confirmed_entry.variant_of(match, inst)
  choch_entry = variant in confirmed_entry.CHOCH_VARIANTS
  choch_step: confirmed_entry.Step | None = None

  # F1: the confirmed reaction may only be entered for a limited time. A setup here has no published plan, so no leg of it can be filled.
  freshness = reaction_freshness.freshness_settings(inst)
  if not choch_entry and reaction_freshness.applies(match, freshness) and reaction_freshness.is_stale(match, freshness, now_ts):
    await _expire_stale_reaction(client, symbol, match, policy, evidence, now_ts)
    return None

  invalidation_quote = (
    evidence.executable_quote
    if evidence.executable_quote is not None else float(spot.price)
  )
  structure_invalidated = not choch_entry and (
    match.direction == "BUY" and invalidation_quote < match.structure_swing
    or match.direction == "SELL" and invalidation_quote > match.structure_swing
  )
  if structure_invalidated:
    try:
      await transition_setup(
        client,
        setup_id,
        INVALIDATED,
        reason_code="structure_invalidated_before_entry",
      )
    except SetupLifecycleError:
      log.exception(
        "v8 setup could not invalidate symbol=%s setup_id=%s",
        symbol,
        setup_id,
      )
    if policy.m5_authoritative_contract:
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        new_state(
          setup_id,
          CONFIRMATION_INVALIDATED,
          now=now_ts,
        ),
        reason_code="structure_invalidated_before_entry",
        message="structure invalidated before an executable entry",
        evidence=evidence,
        status="blocked",
      )
    await emit_lifecycle(
      client,
      INVALIDATED,
      symbol=symbol,
      match_id=setup_id,
      correlation_id=setup_id,
      timeframe=match.source_tf,
      reason_code="structure_invalidated_before_entry",
      message="structure invalidated before an executable entry",
      publish_status=True,
    )
    await _scalp_outcome(
      client, match, scalp_outcome.INVALIDATED_BEFORE_ENTRY, "structure_invalidated_before_entry",
    )
    return None

  if policy.m5_authoritative_contract and not policy.metadata_valid:
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "confirmation_metadata_missing",
      "scanner reaction is missing authoritative confirmation metadata",
      {
        "touch_bar_ts": match.touch_bar_ts,
        "confirmation_bar_ts": match.confirmation_bar_ts,
        "reaction_type": match.reaction_type,
        "structural_zone_id": match.structural_zone_id,
      },
    )
    try:
      await transition_setup(
        client,
        setup_id,
        INVALIDATED,
        reason_code="confirmation_metadata_missing",
      )
    except SetupLifecycleError:
      log.exception(
        "v8 setup could not invalidate missing confirmation metadata "
        "symbol=%s setup_id=%s",
        symbol,
        setup_id,
      )
    await _persist_v8_confirmation_phase(
      client,
      symbol,
      match,
      new_state(
        setup_id,
        CONFIRMATION_INVALIDATED,
        now=now_ts,
      ),
      reason_code="confirmation_metadata_missing",
      message="scanner reaction is missing authoritative confirmation metadata",
      evidence=evidence,
      status="blocked",
    )
    await emit_lifecycle(
      client,
      INVALIDATED,
      symbol=symbol,
      match_id=setup_id,
      correlation_id=setup_id,
      timeframe=match.source_tf,
      reason_code="confirmation_metadata_missing",
      message="scanner reaction is missing authoritative confirmation metadata",
      publish_status=True,
    )
    return None

  confirmation: ExecutionConfirmation | None = None
  trigger = None
  execution_state = await load_execution_confirmation(client, setup_id)
  confirmation_boundary = (
    parse_bar_timestamp(match.confirmation_bar_ts)
    or int(match.issued_at)
  )
  if choch_entry:
    triggered = await _choch_trigger(client, symbol, match, spot, variant, inst, evidence, now_ts)
    if triggered is None:
      return None
    confirmation, choch_step = triggered

  # WORKER_ACKNOWLEDGED / ARMED_WAITING_TRIGGER removed. CONFIRMED setups
  # either wait for retest (outside zone) or continue with zone-presence
  # confirmation (inside zone). M1 is optional preference telemetry.
  if (
    normalize_setup_state(setup_record.state) == CONFIRMED
    and confirmation is None
  ):
    if not execution_eligible:
      execution_state = new_state(
        setup_id,
        WAITING_RETEST,
        now=now_ts,
        zone_exited_at=quote_ts,
      )
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        execution_state,
        reason_code="waiting_retest_entry_zone",
        message="confirmed setup is outside its executable entry zone",
        evidence=evidence,
        metric="waiting_retest",
      )
      return None
    await increment_metric(
      client,
      "zone_presence_immediate_eligible",
      symbol=symbol,
    )
    episode_id = deterministic_episode_id(
      setup_id,
      match.direction,
      match.entry_low,
      match.entry_high,
      confirmation_boundary,
    )
    execution_state = new_state(
      setup_id,
      IN_ZONE_WAITING_M1,
      now=now_ts,
      episode_id=episode_id,
      zone_entered_at=confirmation_boundary,
      last_inside_at=quote_ts,
    )
    await _persist_v8_confirmation_phase(
      client,
      symbol,
      match,
      execution_state,
      reason_code="entry_contract_satisfied",
      message="formed setup is inside its entry zone; M1 is optional",
      evidence=evidence,
      metric="zone_presence_immediate_eligible",
      status="checking",
    )

  # Go opportunities already carry the closed-bar confirmation that created
  # the opportunity.  The worker must not rerun the retired Python M1
  # detector as optional telemetry or as a hidden second authority.
  m1 = None
  if (
    normalize_setup_state(setup_record.state) in {CONFIRMED, PLAN_BUILT}
    and confirmation is None
  ):
    if execution_state is None:
      # Upgrade-safe: an already-confirmed setup from the pre-episode runtime
      # starts a new quote-in-zone retest observation.
      execution_state = new_state(
        setup_id,
        WAITING_RETEST,
        now=now_ts,
        zone_exited_at=quote_ts if not execution_eligible else None,
      )

    if execution_state.phase == CONFIRMATION_PUBLISHED:
      return None

    if execution_state.phase == IMMEDIATE_CONFIRMATION:
      if execution_eligible:
        confirmation = ExecutionConfirmation(
          source=authoritative_source,
          pattern=match.reaction_type,
          bar_ts=confirmation_boundary,
          wick_extreme=None,
          zone_episode_id=str(execution_state.episode_id),
          message="scanner M5 reaction confirmation is authoritative",
        )
      else:
        execution_state = new_state(
          setup_id,
          WAITING_RETEST,
          now=now_ts,
          episode_id=execution_state.episode_id,
          zone_entered_at=execution_state.zone_entered_at,
          zone_exited_at=quote_ts,
          last_inside_at=execution_state.last_inside_at,
          trigger_bar_ts=execution_state.trigger_bar_ts,
          trigger_pattern=execution_state.trigger_pattern,
          trigger_source=execution_state.trigger_source,
          trigger_consumed=True,
        )
        await _persist_v8_confirmation_phase(
          client,
          symbol,
          match,
          execution_state,
          reason_code="waiting_retest",
          message="executable quote left before immediate publication",
          evidence=evidence,
          metric="waiting_retest",
        )
        return None

    if (
      confirmation is None
      and execution_state.phase in {
        WAITING_RETEST,
        TRIGGER_PRICE_LEFT_ZONE,
      }
    ):
      if not execution_eligible:
        if execution_state.zone_exited_at != quote_ts:
          execution_state = new_state(
            setup_id,
            execution_state.phase,
            now=now_ts,
            episode_id=execution_state.episode_id,
            zone_entered_at=execution_state.zone_entered_at,
            zone_exited_at=quote_ts,
            last_inside_at=execution_state.last_inside_at,
            last_evaluated_m1_ts=execution_state.last_evaluated_m1_ts,
            trigger_bar_ts=execution_state.trigger_bar_ts,
            trigger_pattern=execution_state.trigger_pattern,
            trigger_source=execution_state.trigger_source,
            trigger_consumed=execution_state.trigger_consumed,
          )
        await _persist_v8_confirmation_phase(
          client,
          symbol,
          match,
          execution_state,
          reason_code="waiting_retest_entry_zone",
          message="confirmed setup is outside its executable entry zone",
          evidence=evidence,
        )
        return None
      episode_id = deterministic_episode_id(
        setup_id,
        match.direction,
        match.entry_low,
        match.entry_high,
        quote_ts,
      )
      execution_state = new_state(
        setup_id,
        IN_ZONE_WAITING_M1,
        now=now_ts,
        episode_id=episode_id,
        zone_entered_at=quote_ts,
        last_inside_at=quote_ts,
      )
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        execution_state,
        reason_code="waiting_m1_retest",
        message=(
          "retest entered execution distance; waiting for fresh M1"
          if policy.m1_required_on_retest
          else "retest entered execution distance; checking optional M1"
        ),
        evidence=evidence,
        metric="zone_episode_started",
      )
      await increment_metric(
        client,
        "zone_reentered",
        symbol=symbol,
      )

    if confirmation is None and execution_state.phase in {
      IN_ZONE_WAITING_M1,
      TRIGGER_READY,
    }:
      episode_start = max(
        int(execution_state.zone_entered_at or quote_ts),
        confirmation_boundary + 1,
      )
      trigger = None
      latest_evaluated = None
      if trigger is None:
        if policy.m1_required_on_retest:
          execution_state = new_state(
            setup_id,
            IN_ZONE_WAITING_M1,
            now=now_ts,
            episode_id=execution_state.episode_id,
            zone_entered_at=execution_state.zone_entered_at,
            last_inside_at=quote_ts,
            last_evaluated_m1_ts=(
              latest_evaluated
              if latest_evaluated is not None
              else execution_state.last_evaluated_m1_ts
            ),
          )
          await _persist_v8_confirmation_phase(
            client,
            symbol,
            match,
            execution_state,
            reason_code="micro_confirmation_missing",
            message="Trendline V2 interaction is waiting for a fresh M1 reclaim",
            evidence=evidence,
            metric="trendline_v2_m1_missing",
            status="checking",
          )
          return None
        confirmation_source = authoritative_source
        trigger = ExecutionConfirmation(
          source=confirmation_source,
          pattern=match.reaction_type,
          bar_ts=quote_ts,
          wick_extreme=None,
          zone_episode_id=str(execution_state.episode_id or ""),
          message="entry-zone presence authorized execution without M1",
        )
        execution_state = new_state(
          setup_id,
          TRIGGER_READY,
          now=now_ts,
          episode_id=execution_state.episode_id,
          zone_entered_at=execution_state.zone_entered_at,
          last_inside_at=quote_ts,
          last_evaluated_m1_ts=(
            latest_evaluated
            if latest_evaluated is not None
            else execution_state.last_evaluated_m1_ts
          ),
          trigger_bar_ts=quote_ts,
          trigger_pattern=match.reaction_type,
          trigger_source=confirmation_source,
          trigger_consumed=True,
        )
        await _persist_v8_confirmation_phase(
          client,
          symbol,
          match,
          execution_state,
          reason_code="entry_contract_satisfied",
          message="quote entered the executable entry zone; M1 optional",
          evidence=evidence,
          metric="reaction_entry_contract_satisfied",
          status="checking",
        )
      else:
        confirmation_source = M1_RETEST

      trigger_bar_ts = int(trigger.bar_ts)
      validity_bars = max(
        1,
        int(runtime_config.auto_algo.lifecycle.retest.trigger_validity_bars),
      )
      trigger_deadline = trigger_bar_ts + 60 + validity_bars * 60
      if quote_ts > trigger_deadline:
        execution_state = new_state(
          setup_id,
          IN_ZONE_WAITING_M1 if execution_eligible else WAITING_RETEST,
          now=now_ts,
          episode_id=execution_state.episode_id,
          zone_entered_at=execution_state.zone_entered_at,
          zone_exited_at=None if execution_eligible else quote_ts,
          last_inside_at=(
            quote_ts
            if execution_eligible else execution_state.last_inside_at
          ),
          last_evaluated_m1_ts=trigger_bar_ts,
          trigger_bar_ts=trigger_bar_ts,
          trigger_pattern=trigger.pattern,
          trigger_source=confirmation_source,
          trigger_consumed=True,
        )
        await _persist_v8_confirmation_phase(
          client,
          symbol,
          match,
          execution_state,
          reason_code="stale_m1_trigger_ignored",
          message="M1 retest trigger exceeded its execution validity window",
          evidence=evidence,
          metric="reaction_stale_m1_ignored",
        )
        if policy.m1_required_on_retest:
          await _persist_v8_confirmation_phase(
            client,
            symbol,
            match,
            new_state(
              setup_id,
              IN_ZONE_WAITING_M1 if execution_eligible else WAITING_RETEST,
              now=now_ts,
              episode_id=execution_state.episode_id,
              zone_entered_at=execution_state.zone_entered_at,
              zone_exited_at=None if execution_eligible else quote_ts,
              last_inside_at=execution_state.last_inside_at,
              last_evaluated_m1_ts=trigger_bar_ts,
            ),
            reason_code="micro_confirmation_stale",
            message="stale Trendline V2 M1 trigger ignored; waiting for a new one",
            evidence=evidence,
            metric="trendline_v2_m1_stale",
          )
          return None
        confirmation_source = authoritative_source
        trigger = ExecutionConfirmation(
          source=confirmation_source,
          pattern=match.reaction_type,
          bar_ts=quote_ts,
          wick_extreme=None,
          zone_episode_id=str(execution_state.episode_id or ""),
          message="stale M1 ignored; entry-zone presence authorized execution",
        )
        trigger_bar_ts = quote_ts
      if not execution_eligible:
        execution_state = new_state(
          setup_id,
          TRIGGER_PRICE_LEFT_ZONE,
          now=now_ts,
          episode_id=execution_state.episode_id,
          zone_entered_at=execution_state.zone_entered_at,
          zone_exited_at=quote_ts,
          last_inside_at=execution_state.last_inside_at,
          last_evaluated_m1_ts=trigger_bar_ts,
          trigger_bar_ts=trigger_bar_ts,
          trigger_pattern=trigger.pattern,
          trigger_source=confirmation_source,
          trigger_consumed=True,
        )
        await _persist_v8_confirmation_phase(
          client,
          symbol,
          match,
          execution_state,
          reason_code="trigger_price_left_zone",
          message="M1 trigger closed but executable quote already left the zone",
          evidence=evidence,
          metric="reaction_trigger_price_left_zone",
        )
        return None
      execution_state = new_state(
        setup_id,
        TRIGGER_READY,
        now=now_ts,
        episode_id=execution_state.episode_id,
        zone_entered_at=execution_state.zone_entered_at,
        last_inside_at=quote_ts,
        last_evaluated_m1_ts=trigger_bar_ts,
        trigger_bar_ts=trigger_bar_ts,
        trigger_pattern=trigger.pattern,
        trigger_source=confirmation_source,
        trigger_consumed=True,
      )
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        execution_state,
        reason_code=(
          "m1_retest_triggered"
          if confirmation_source == M1_RETEST
          else "entry_contract_satisfied"
        ),
        message=(
          "fresh in-zone M1 trigger accepted for current retest episode"
          if confirmation_source == M1_RETEST
          else "entry-zone presence authorized execution without M1"
        ),
        evidence=evidence,
        metric=(
          "reaction_m1_trigger_found"
          if confirmation_source == M1_RETEST
          else "reaction_entry_contract_ready"
        ),
        status="checking",
      )
      confirmation = ExecutionConfirmation(
        source=confirmation_source,
        pattern=trigger.pattern,
        bar_ts=trigger_bar_ts,
        wick_extreme=trigger.wick_extreme,
        zone_episode_id=str(execution_state.episode_id),
        message=trigger.message,
      )

  if confirmation is None:
    # M1 pattern is preference telemetry. Zone presence alone authorizes
    # publication for every family once the entry contract is satisfied.
    if not execution_eligible or policy.m1_required_on_retest:
      return None
    episode_id = deterministic_episode_id(
      setup_id,
      match.direction,
      match.entry_low,
      match.entry_high,
      confirmation_boundary,
    )
    trigger = None
    if trigger is not None:
      confirmation = ExecutionConfirmation(
        source=M1_RETEST,
        pattern=trigger.pattern,
        bar_ts=int(trigger.bar_ts),
        wick_extreme=trigger.wick_extreme,
        zone_episode_id=episode_id,
        message=trigger.message,
      )
    else:
      confirmation = ExecutionConfirmation(
        source=authoritative_source,
        pattern=match.reaction_type,
        bar_ts=confirmation_boundary,
        wick_extreme=None,
        zone_episode_id=episode_id,
        message="entry-zone presence authorized execution without M1",
      )
    execution_state = new_state(
      setup_id,
      TRIGGER_READY,
      now=now_ts,
      episode_id=episode_id,
      zone_entered_at=quote_ts,
      last_inside_at=quote_ts,
      trigger_bar_ts=confirmation.bar_ts,
      trigger_pattern=confirmation.pattern,
      trigger_source=confirmation.source,
      trigger_consumed=True,
    )
    await _persist_v8_confirmation_phase(
      client,
      symbol,
      match,
      execution_state,
      reason_code="entry_contract_satisfied",
      message=confirmation.message,
      evidence=evidence,
      metric="setup_zone_presence_ready",
      status="checking",
    )

  entry_reference = _executable_spot_price(spot, match.direction)
  execution_match = match
  if choch_step is not None:
    # One market order: every check below judges that price, and the stop is the step's distance from it.
    execution_match = replace(match, entry_low=float(entry_reference), entry_high=float(entry_reference), confirmed_stop_pips=choch_step.stop_pips)
  if (
    isinstance(getattr(match, "trendline_v2", None), dict)
    and str(match.trendline_v2.get("version", "")).casefold() == "v2"
    and confirmation is not None
    and confirmation.source == M1_RETEST
  ):
    trendline_telemetry = dict(match.trendline_v2)
    trendline_telemetry.update({
      "micro_confirmation_type": confirmation.pattern,
      "confirmation_at": int(confirmation.bar_ts),
      "entry_reason": "causal_confirmed_m5_reclaim_fresh_m1",
    })
    execution_match = replace(match, trendline_v2=trendline_telemetry)
  if policy.m5_authoritative_contract and confirmation.source == M1_RETEST:
    validity_bars = max(
      1,
      int(runtime_config.auto_algo.lifecycle.retest.trigger_validity_bars),
    )
    trigger_expiry = confirmation.bar_ts + 60 + validity_bars * 60
    execution_match = replace(
      match,
      expires_at=min(int(match.expires_at), trigger_expiry),
    )
  if match_bypasses_opposing_structure(execution_match):
    # Native-room scalp/range policy is provenance-neutral.
    room_entries = ()
  else:
    # Go owns technical structure. Read only the barrier book the
    # analysis-engine publishes (already width-gated, merged and reconciled
    # there); never reconstruct a competing Python zone book.
    zone_book = await read_go_zone_book(client, symbol, now=now_ts)
    if zone_book.state is ZoneBookState.UNAVAILABLE:
      # "Go has not told us" is not "nothing is in the way": a missing, stale,
      # malformed or untrustworthy book holds this NEW autonomous admission
      # (non-terminal, retained: the next cycle reads the book again until the
      # match itself expires). Nothing is claimed yet, and no existing position
      # is touched - this function only builds initial plans.
      await increment_metric(
        client, "zone_book_unavailable", symbol=symbol,
        dimensions={"reason": str(zone_book.reason or "unknown").split(":")[0]},
      )
      await record_route_outcome(
        client,
        match,
        stage="opposing_barrier",
        status="waiting",
        reason_code="zone_book_unavailable",
        message=(
          f"Go opposing-barrier book unavailable ({zone_book.reason}); "
          "new plan held, intent retained"
        ),
        measured=zone_book.telemetry(),
        retained=True,
        publish_status=False,
      )
      return None
    room_entries = zone_book.entries
  pip_size = units.pip_size(symbol)
  room_planned, room_reference_source = zone_proximal_room_reference(
    direction=execution_match.direction,
    spot_price=entry_reference,
    candidate_entry_low=execution_match.entry_low,
    candidate_entry_high=execution_match.entry_high,
    pip_size=pip_size,
    atr=execution_match.atr,
  )
  shared_boundary_state: dict[str, object] = {"applied": False}
  if room_entries:
    before_shared = len(room_entries)
    room_entries, shared_boundary_state = filter_shared_boundary_opposing_entries(
      room_entries,
      direction=execution_match.direction,
      candidate_entry_low=execution_match.entry_low,
      candidate_entry_high=execution_match.entry_high,
      pip_size=pip_size,
      atr=execution_match.atr,
      planned_entry=room_planned,
    )
    shared_boundary_state = {
      **shared_boundary_state,
      "entries_before_filter": before_shared,
    }
  target_room = evaluate_structural_target_room(
    direction=execution_match.direction,
    planned_entry_price=room_planned,
    candidate_entry_low=execution_match.entry_low,
    candidate_entry_high=execution_match.entry_high,
    configured_target_pips=execution_match.targets_pips,
    actionable_entries=room_entries,
    atr=execution_match.atr,
    pip_size=pip_size,
    barrier_buffer_atr=instrument_geometry.structural_barrier_buffer_atr(
      symbol,
    ),
    min_capped_target_pips=float(
      runtime_config.auto_algo.actionability.target_room.minimum_capped_target_pips
    ),
    execution_cost_pips=float(runtime_config.execution.policy.execution_cost_pips),
    room_reference_source=room_reference_source,
    executable_entry_price=entry_reference,
    shared_boundary_state=shared_boundary_state,
    allow_same_wall_overlap=is_technique_or_confluence(
      execution_match.strategy,
    ),
  )
  if not target_room.allowed:
    # A structural rejection is final whatever the setup's relation to the bias. A counter-bias label does not make an
    # entry inside an opposing zone, a zone-overlapped entry or a major wall with no room valid: those are geometry, and a
    # counter-trend technique that is valid has no opposing zone in the way (an invalidated zone is not in the book). An
    # exception that once kept counter-bias setups past those codes when "usable room" cleared the floor was unreachable
    # (every one of those codes has negative room by construction) and is removed rather than left looking like a bypass.
    room_measured = dict(target_room.measured or {})
    if target_room.opposing_entry is not None:
      # Diagnostic only: which zones make the barrier that blocked this candidate. Read from the decision already
      # taken; it changes neither the rejection nor its reason.
      room_measured["opposing_barrier"] = describe_blocking_barrier(
        target_room.opposing_entry,
        direction=execution_match.direction,
        planned_entry=room_planned,
        candidate_entry_low=execution_match.entry_low,
        candidate_entry_high=execution_match.entry_high,
        reason_code=str(target_room.reason_code or ""),
        measured=room_measured,
      )
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      str(target_room.reason_code or "opposing_structure_blocked"),
      target_room.message
      or "planned entry conflicts with opposing actionable structure",
      room_measured,
    )
    await increment_metric(
      client,
      "target_room_rejected",
      symbol=symbol,
      dimensions={"reason": str(target_room.reason_code or "unknown")},
    )
    return None
  match_for_plan = execution_match
  if (
    target_room.opposing_entry is not None
    and target_room.fitted_targets_pips
    and tuple(target_room.fitted_targets_pips) != tuple(execution_match.targets_pips)
  ):
    # Fitted targets must only ever equal the full configured ladder now.
    # Refuse silent shrink-to-one-tiny-TP (live 2026-08-06 +9 pip full exit).
    log.warning(
      "v8 ignoring non-matching fitted_targets_pips match=%s fitted=%s configured=%s",
      execution_match.match_id,
      target_room.fitted_targets_pips,
      execution_match.targets_pips,
    )

  claimed = await claim_active_thesis(
    client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id,
  )
  if not claimed:
    await _record_v8_build_rejected(
      client, symbol, match, "thesis_already_owned",
      f"thesis {match.thesis_id!r} is already owned by a different setup - "
      "one active thesis may own at most one autonomous initial plan",
      {},
    )
    return None

  async def _release_claims() -> None:
    await release_active_thesis(
      client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id,
    )
    await release_entry_zone(client, symbol=symbol, setup_id=setup_id)

  # News window: a lookup failure retains the intent (non-terminal wait);
  # an active window is preference telemetry only (matches old preflight
  # executable=True behavior).
  news_now = int(datetime.now(timezone.utc).timestamp())
  try:
    news_event = await _news_guard_hit(
      symbol, news_now,
    )
  except Exception:
    await _release_claims()
    await record_route_outcome(
      client,
      match,
      stage="news",
      status="waiting",
      reason_code="news_guard_unavailable",
      message="news guard unavailable; intent retained",
      retained=True,
      publish_status=False,
    )
    return None
  if news_event is not None:
    log.info(
      "v8 news preference observed symbol=%s title=%s",
      symbol, news_event.get("title", "unknown"),
    )

  try:
    overlap_blocker = await reserve_entry_zone(
      client,
      symbol=symbol,
      setup_id=setup_id,
      strategy=str(match_for_plan.strategy),
      direction=str(match_for_plan.direction),
      # The zone, not the fill price, is the corridor a tapped zone claims.
      low=float(match.entry_low if choch_step is not None else match_for_plan.entry_low),
      high=float(match.entry_high if choch_step is not None else match_for_plan.entry_high),
      atr=float(match_for_plan.atr or 0.0),
      now=now_ts,
      quality=float(match_for_plan.quality_overall or 0.0),
    )
  except ReservationUnavailable:
    await _release_claims()
    await record_route_outcome(
      client,
      match,
      stage="candidate_claim",
      status="waiting",
      reason_code="entry_zone_reservation_unavailable",
      message="entry corridor reservation unavailable; intent retained",
      retained=True,
      publish_status=False,
    )
    return None
  if overlap_blocker is not None:
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "entry_zone_overlap_same_direction",
      (
        f"{match_for_plan.direction} zone "
        f"{match_for_plan.entry_low:.5f}-{match_for_plan.entry_high:.5f} "
        f"overlaps {overlap_blocker.strategy} zone "
        f"{overlap_blocker.low:.5f}-{overlap_blocker.high:.5f} "
        "admitted within the last 45 minutes"
      ),
      {
        "overlap_setup_id": overlap_blocker.setup_id,
        "overlap_strategy": overlap_blocker.strategy,
        "overlap_low": overlap_blocker.low,
        "overlap_high": overlap_blocker.high,
        "overlap_reserved_at": overlap_blocker.reserved_at,
      },
    )
    return None

  exposures = await load_active_exposures(client)
  # Opposite-direction exposure is owned by the instrument policy
  # (config/instruments.yml exposure.opposite_position), never by strategy name
  # or family. FX: always blocked. XAU: >= 150 pips from every opposite group,
  # or >= 80 when the incoming trade is in the scalp lane (catalog ``m1_scalp``
  # trait, ``exposure_lane``). A missing/invalid policy fails closed.
  try:
    opposite_policy = instrument_geometry.opposite_position_policy(symbol)
  except EffectiveInstrumentError as exc:
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "opposite_exposure_policy_unavailable",
      str(exc),
      {"symbol": symbol},
    )
    return None
  opposite = evaluate_opposite_exposure(
    symbol,
    match_for_plan.direction,
    float(entry_reference),
    exposures,
    opposite_policy,
    lane=exposure_lane(str(getattr(match_for_plan, "strategy", "") or "")),
  )
  if not opposite.allowed:
    await _release_claims()
    log.info(
      "v8 opposite exposure blocked symbol=%s match_id=%s reason=%s %s",
      symbol,
      match.match_id[:12],
      opposite.reason_code,
      opposite.message,
    )
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      str(opposite.reason_code),
      opposite.message,
      dict(opposite.measured or {}),
    )
    return None
  if opposite.reason_code == XAU_OPPOSITE_SEPARATION_SATISFIED:
    log.info(
      "v8 opposite exposure separated symbol=%s match_id=%s %s",
      symbol,
      match.match_id[:12],
      opposite.message,
    )
  candidate_is_scalp = is_scalp_strategy(
    str(getattr(match_for_plan, "strategy", "") or ""),
    strategy_mode=str(
      getattr(match_for_plan, "strategy_mode", "") or ""
    ) or None,
  )
  exposure = evaluate_entry_against_exposure(
    direction=match_for_plan.direction,
    entry_price=float(entry_reference),
    exposures=exposures,
    candidate_symbol=symbol,
    same_direction_size_fraction=float(
      runtime_config.auto_algo.risk.position_limits.same_direction_stack_size_fraction
    ),
    # Non-scalp may same-dir stack at 60% only after every open plan has
    # booked TP2 and the candidate is Tier A. Scalps may stack freely.
    # (Same-direction behavior is unchanged by the opposite-exposure policy.)
    allow_same_direction_stack=candidate_is_scalp,
    candidate_tier=str(getattr(match_for_plan, "tier", "") or ""),
  )
  if exposure.block:
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      str(exposure.reason_code or "same_direction_exposure_blocked"),
      exposure.message,
      dict(exposure.measured or {}),
    )
    return None
  same_direction_stack = bool(exposure.same_direction_stack)
  if same_direction_stack:
    log.info(
      "v8 same-direction stack symbol=%s match_id=%s %s",
      symbol,
      match.match_id[:12],
      exposure.message,
    )

  # Zone-split capability + required-limit-side checks: mirror old preflight
  # policy gates against the fresh policy evaluation for the plan-time match.
  side_aware_quote = _executable_spot_price(spot, match_for_plan.direction)
  fixed_rr_target = instrument_geometry.fixed_reward_risk(symbol) is not None
  fixed_rr_metrics: list[tuple[str, str, dict[str, str]]] = []
  # 2026-09 (Key Level structural repair Phase 2): restores a real opposing-
  # wall room cap on the fixed_rr ladder - deleted outright by PR #499
  # ("we work on technique zone not calculate opposing zone blindly"),
  # after which this call always passed available_target_room_pips=None
  # (confirmed by grep: zero production callers passed a real value since).
  # target_room (computed above against this same match_for_plan -
  # match_for_plan = execution_match, never reassigned since) already
  # measures room against the identical StructuralBarrierBook-derived
  # opposing entries feeding the room/containment check just above; reusing
  # its "room_pips" here avoids a second, possibly-divergent room lookup.
  # None when no opposing barrier was found (evaluate_execution_policy's
  # own "available_room is not None" guard already treats that as
  # unconstrained, matching today's behavior) or when the flag is off.
  available_target_room_pips = None
  # Dynamic exits (owner, 16 Dec 2026): a non-scalp plan on an instrument that declares a shorter ladder (XAU) keeps the full ladder unless the opposing technical barrier
  # in front of its entry (the room measured above) cannot hold it; then the policy takes the reduced ladder, the single 1R, or refuses (execution_policy.room_cap_pips).
  available_target_room_pips = room_cap_pips(
    getattr(inst, "targeting", None), target_room, scalp=is_scalp_strategy(str(getattr(match_for_plan, "strategy", "") or ""), strategy_mode=str(getattr(match_for_plan, "strategy_mode", "") or "") or None),
  )
  gate_policy = evaluate_execution_policy(
    match_for_plan,
    spot_price=spot.price,
    executable_quote=side_aware_quote,
    regime=regime,
    pip_size=units.pip_size(symbol),
    cfg=None,
    available_target_room_pips=available_target_room_pips,
    metric_sink=_collect_fixed_rr_metric_sink(fixed_rr_metrics),
    now=now_ts,
  )
  for metric_name, metric_symbol, metric_dims in fixed_rr_metrics:
    # Counters are telemetry: a Redis failure here must never block a plan.
    try:
      await increment_metric(
        client,
        metric_name,
        symbol=metric_symbol,
        dimensions=metric_dims,
      )
    except Exception:
      log.exception("policy metric failed name=%s symbol=%s", metric_name, metric_symbol)
  gate_measured = dict(gate_policy.measured)
  if gate_measured.get("risk_capped_entry_reason"):
    # RC-1 diagnostics: one structured line per evaluated opportunity (original and refined zone, invalidation, risk before and after, legs and their risk, route, room).
    log.info(
      "risk_capped_entry id=%s strategy=%s reason=%s allowed=%s original_zone=%s-%s refined_zone=%s-%s width_pips=%s invalidation=%s original_max_risk_pips=%s "
      "refined_max_risk_pips=%s risk_reduction_pips=%s legs=%s leg_risk_pips=%s route=%s room_before_pips=%s room_after_pips=%s rejection=%s",
      getattr(match_for_plan, "opportunity_id", None) or getattr(match_for_plan, "match_id", None), getattr(match_for_plan, "strategy", None),
      gate_measured.get("risk_capped_entry_reason"), gate_policy.allowed,
      gate_measured.get("original_entry_zone_low"), gate_measured.get("original_entry_zone_high"),
      gate_measured.get("refined_entry_zone_low"), gate_measured.get("refined_entry_zone_high"), gate_measured.get("refined_entry_zone_width_pips"),
      gate_measured.get("structural_invalidation"), gate_measured.get("original_max_risk_pips"), gate_measured.get("refined_max_risk_pips"),
      gate_measured.get("risk_reduction_pips"), gate_measured.get("planned_leg_entry_prices"), gate_measured.get("risk_capped_leg_stop_pips"),
      gate_measured.get("planned_execution_route"), gate_measured.get("target_room_before_refinement_pips"), gate_measured.get("remaining_target_room_pips"),
      None if gate_policy.allowed else gate_policy.reason_code,
    )
  if fixed_rr_target and not gate_policy.allowed:
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      gate_policy.reason_code,
      gate_policy.message,
      gate_measured,
    )
    return None
  gate_entry_distribution = str(gate_measured.get("entry_distribution", "single"))
  if (
    gate_entry_distribution == "zone_split"
    and not runtime_config.execution.zone_scaling.fill_enabled
  ):
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "zone_split_capability_unavailable",
      "execution policy requires disabled zone-fill capability",
      gate_measured,
    )
    return None
  gate_order_type = (
    "market" if choch_step is not None
    else gate_policy.policy.order_type_preference
    if gate_policy.policy is not None else "either"
  )
  gate_direction = str(match_for_plan.direction).upper()
  gate_entry_low = float(
    gate_measured.get("planned_entry_zone_low", match_for_plan.entry_low)
  )
  gate_entry_high = float(
    gate_measured.get("planned_entry_zone_high", match_for_plan.entry_high)
  )
  gate_zone_width = gate_entry_high - gate_entry_low
  gate_limit_side_valid = (
    gate_direction == "BUY"
    and (
      gate_entry_high <= spot.price
      or (
        gate_entry_low <= spot.price < gate_entry_high
        and spot.price - gate_entry_low >= gate_zone_width * 0.35
      )
    )
    or gate_direction == "SELL"
    and (
      gate_entry_low >= spot.price
      or (
        gate_entry_low < spot.price <= gate_entry_high
        and gate_entry_high - spot.price >= gate_zone_width * 0.35
      )
    )
  )
  if gate_order_type == "limit" and not gate_limit_side_valid:
    await _release_claims()
    await record_route_outcome(
      client,
      match,
      stage="policy",
      status="waiting",
      reason_code="required_limit_side_unavailable",
      message="required limit entry is not currently on a valid broker side",
      measured=gate_measured,
      retained=True,
      publish_status=False,
    )
    return None
  try:
    # Native XAU scalping 1:2: after TP1 books (50%), move SL to BE for the
    # runner — same contract as other multi-target plans. C# runtime only
    # applies BE when HighestBookedTargetIndex advances (actual broker
    # close), so deferred/touch-only TP1 cannot arm BE. 1:1 single-exit
    # plans still leave be_after unset via closes_at_first_target.
    # F1: measured on every plan the rule bounds; the builder refuses one whose entry window is already over.
    publication_ts = int(datetime.now(timezone.utc).timestamp())
    # GATE1: the size of this plan follows its strategy's settled expectancy and the day's realized R. Only size moves; nothing is refused here.
    risk_decision = await live_gate.decide(client, symbol, live_gate.strategy_id_of(match_for_plan), now=publication_ts)
    if choch_step is not None:
      gate_measured.update(choch_step.evidence())
      gate_measured["ce_entry_price"] = float(entry_reference)
    gate_measured["risk_tier"] = risk_decision.tier
    gate_measured["risk_multiplier"] = float(risk_decision.multiplier)
    gate_measured["day_brake"] = risk_decision.brake
    if reaction_freshness.applies(match_for_plan, freshness):
      gate_measured["confirmation_age_seconds_at_publish"] = reaction_freshness.age_seconds(match_for_plan, publication_ts)
      gate_measured["reaction_freshness_max_minutes"] = freshness.max_minutes
    sizing_record: dict = {}
    plan = build_trade_plan_from_strategy_match(
      match_for_plan,
      plan_id=_v8_plan_id(match_for_plan),
      setup_id=setup_id,
      thesis_id=match.thesis_id,
      pip_size=Decimal(str(units.pip_size(symbol))),
      spot_price=spot.price,
      regime=regime,
      cfg=inst,
      executable_quote=entry_reference,
      confirmation_source=confirmation.source,
      execution_confirmation_bar_ts=confirmation.bar_ts,
      zone_episode_id=confirmation.zone_episode_id,
      trigger_wick_extreme=confirmation.wick_extreme,
      max_volume=int(instrument_geometry.plan_max_volume(symbol)),
      # Go opportunities carry an authority-owned technical expiry.  Do not
      # re-anchor that deadline at Python publication time.
      now_ts=None,
      publication_ts=publication_ts,
      same_direction_stack=same_direction_stack,
      same_direction_size_fraction=float(
        runtime_config.auto_algo.risk.position_limits.same_direction_stack_size_fraction
      ),
      be_after_target_index=0,
      approved_measured=gate_measured,
      account_equity=await load_account_equity(client, symbol),
      # FX3: a JPY-quoted pair is estimated with the live USDJPY pip value (the executor's rule); any other pair keeps the configured one.
      pip_value_per_lot=await live_pip_value_per_lot(client, symbol, instrument_geometry.instrument_runtime(symbol).units),
      risk_scale=risk_decision.multiplier,
      sizing_record=sizing_record,
      risk_tags=risk_decision.tags() if risk_decision.tier != "off" or risk_decision.brake else (),
    )
  except TradePlanBuildRejected as exc:
    await _release_claims()
    rejection_measured = {
      **(
        target_room.measured
        if target_room.opposing_entry is not None
        else {}
      ),
      **exc.measured,
    }
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      exc.reason_code,
      exc.message,
      rejection_measured,
    )
    # Terminalize already ran inside _record_v8_build_rejected. Persist
    # confirmation phase for reaction-family setups when confirmation exists.
    terminal_state = (
      EXPIRED
      if exc.reason_code == "policy_reward_risk_insufficient"
      else INVALIDATED
    )
    lifecycle_reason = (
      (
        "m1_trigger_expired"
        if confirmation.source == M1_RETEST
        else "confirmation_expired"
      )
      if terminal_state == EXPIRED
      else f"v8_{exc.reason_code}"
    )
    if policy.m5_authoritative_contract:
      await _persist_v8_confirmation_phase(
        client,
        symbol,
        match,
        new_state(
          setup_id,
          (
            CONFIRMATION_EXPIRED
            if terminal_state == EXPIRED
            else CONFIRMATION_INVALIDATED
          ),
          now=now_ts,
          episode_id=confirmation.zone_episode_id,
          trigger_bar_ts=confirmation.bar_ts,
          trigger_pattern=confirmation.pattern,
          trigger_source=confirmation.source,
          trigger_consumed=True,
        ),
        reason_code=lifecycle_reason,
        message=exc.message,
        evidence=evidence,
        status="expired" if terminal_state == EXPIRED else "blocked",
      )
    return None
  except TradePlanError as exc:
    # Defense in depth: builder should already wrap validate() failures as
    # TradePlanBuildRejected. Still release claims if a TradePlanError escapes.
    await _release_claims()
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "trade_plan_invalid",
      str(exc),
      {},
    )
    return None
  except Exception as exc:
    # Live 2026-08-20: uncaught exception after claim_active_thesis left
    # analysis:active_thesis:XAU:1681edb5 orphaned for ~24h and blocked
    # later scalping with thesis_already_owned. Always release on unexpected fail.
    await _release_claims()
    log.exception(
      "v8 plan publish failed after thesis claim symbol=%s setup_id=%s "
      "match_id=%s",
      symbol,
      setup_id,
      match.match_id,
    )
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "v8_publish_exception",
      f"{type(exc).__name__}: {exc}",
      {},
    )
    return None

  # Instrument-owned same-direction exposure bound (config/instruments.yml
  # exposure.same_direction). Absent: the legacy behaviour is unchanged. Present:
  # the group is admitted only if the symbol's pending, submitted and open groups
  # plus this one fit the group and risk limits; the slot is reserved atomically
  # here and held until the plan is visible in the executor runtime.
  group_slot_held = False
  if symbol.upper() in {"XAU", "XAUUSD"} and plan.entry.legs and (
    plan.entry.min_leg_spacing is not None or gate_measured.get("planned_ladder_ratio_profile") == "auto_vc"
  ):
    # X3: which volume split the non-scalp XAU ladder was planned with (auto_vc = execution.xau_ladder.auto_ratios, default = 60/20/20).
    await increment_metric(
      client, "xau_ladder_ratio_profile", symbol=symbol,
      dimensions={"profile": str(gate_measured.get("planned_ladder_ratio_profile") or "default")},
    )
  try:
    group_policy = instrument_geometry.same_direction_policy(symbol)
  except EffectiveInstrumentError as exc:
    await _release_claims()
    await _record_v8_build_rejected(
      client, symbol, match, "same_direction_policy_invalid", str(exc), {"symbol": symbol},
    )
    return None
  if group_policy is not None:
    group_units = await effective_units(client, symbol, instrument_geometry.instrument_runtime(symbol).units)
    try:
      incoming_group = IncomingGroup(
        setup_id=setup_id,
        plan_id=plan.plan_id,
        symbol=symbol,
        direction=str(match_for_plan.direction).upper(),
        strategy=str(match_for_plan.strategy),
        thesis_id=match.thesis_id,
        structural_id=(
          None if plan.source_structure is None else plan.source_structure.structure_id
        ),
        risk_amount=planned_plan_risk(
          plan,
          equity=await load_account_equity(client, symbol),
          units=group_units,
        ),
      )
      group_decision = await admit_group(
        client, policy=group_policy, incoming=incoming_group, units=group_units,
      )
    except Exception:
      # Redis (or the reservation script) failed: the exposure cannot be established, so
      # nothing is admitted, and the claims taken above must not be orphaned.
      log.exception("v8 group exposure unavailable symbol=%s setup_id=%s", symbol, setup_id)
      await _release_claims()
      await record_route_outcome(
        client,
        match,
        stage="candidate_claim",
        status="waiting",
        reason_code=RESERVATION_UNAVAILABLE,
        message="group exposure could not be established; intent retained",
        retained=True,
        publish_status=False,
      )
      return None
    for _skipped in group_decision.measured.get("skipped_risk_free_plan_ids") or ():
      # X4: a live group was not counted because TP2 is booked and its stop leaves at most the break-even buffer of risk.
      await increment_metric(client, "same_direction_risk_free_skipped", symbol=symbol)
    if not group_decision.allowed:
      await _release_claims()
      log.info(
        "v8 group exposure refused symbol=%s match_id=%s reason=%s %s",
        symbol, match.match_id[:12], group_decision.reason_code, group_decision.message,
      )
      if group_decision.reason_code == EXPOSURE_UNKNOWN:
        # A stale snapshot or an executor blip is not a verdict on this setup: keep the
        # intent and look again, as a Redis outage does.
        await record_route_outcome(
          client,
          match,
          stage="candidate_claim",
          status="waiting",
          reason_code=EXPOSURE_UNKNOWN,
          message=group_decision.message,
          measured=dict(group_decision.measured),
          retained=True,
          publish_status=False,
        )
        return None
      await _record_v8_build_rejected(
        client, symbol, match, str(group_decision.reason_code),
        group_decision.message, dict(group_decision.measured),
      )
      return None
    group_slot_held = True

  # FX1: instrument-owned cap on correlated exposure ACROSS FX pairs (config/instruments.yml exposure.currency): a group is admitted only if it puts no more than N
  # groups on the same side of any currency (BUY EURUSD = long EUR, short USD). Absent (and always for XAU): nothing changes. The slot is reserved atomically on both
  # currency sides; a refusal gives back the per-symbol slot taken above.
  currency_slot_held = False
  try:
    currency_policy = instrument_geometry.currency_exposure_policy(symbol)
  except EffectiveInstrumentError as exc:
    if group_slot_held:
      await release_group_slot(client, symbol=symbol, direction=str(match_for_plan.direction), setup_id=setup_id)
    await _release_claims()
    await _record_v8_build_rejected(
      client, symbol, match, "currency_exposure_policy_invalid", str(exc), {"symbol": symbol},
    )
    return None
  if currency_policy is not None:
    try:
      currency_decision = await admit_currency_group(
        client,
        policy=currency_policy,
        incoming=IncomingGroup(
          setup_id=setup_id,
          plan_id=plan.plan_id,
          symbol=symbol,
          direction=str(match_for_plan.direction).upper(),
          strategy=str(match_for_plan.strategy),
          thesis_id=match.thesis_id,
          structural_id=None if plan.source_structure is None else plan.source_structure.structure_id,
          risk_amount=None,
        ),
      )
    except Exception:
      log.exception("v8 currency exposure unavailable symbol=%s setup_id=%s", symbol, setup_id)
      if group_slot_held:
        await release_group_slot(client, symbol=symbol, direction=str(match_for_plan.direction), setup_id=setup_id)
      await _release_claims()
      await record_route_outcome(
        client,
        match,
        stage="candidate_claim",
        status="waiting",
        reason_code=RESERVATION_UNAVAILABLE,
        message="currency exposure could not be established; intent retained",
        retained=True,
        publish_status=False,
      )
      return None
    if not currency_decision.allowed:
      if group_slot_held:
        await release_group_slot(client, symbol=symbol, direction=str(match_for_plan.direction), setup_id=setup_id)
      await _release_claims()
      log.info(
        "v8 currency exposure refused symbol=%s match_id=%s reason=%s %s",
        symbol, match.match_id[:12], currency_decision.reason_code, currency_decision.message,
      )
      if currency_decision.reason_code == EXPOSURE_UNKNOWN:
        await record_route_outcome(
          client,
          match,
          stage="candidate_claim",
          status="waiting",
          reason_code=EXPOSURE_UNKNOWN,
          message=currency_decision.message,
          measured=dict(currency_decision.measured),
          retained=True,
          publish_status=False,
        )
        return None
      try:
        await increment_metric(
          client,
          "currency_exposure_refused",
          symbol=symbol,
          dimensions={
            "currency": str(currency_decision.measured.get("currency") or ""),
            "direction": str(currency_decision.measured.get("currency_side") or ""),
          },
        )
      except Exception:
        log.exception("currency_exposure_refused metric not recorded symbol=%s", symbol)
      await _record_v8_build_rejected(
        client, symbol, match, str(currency_decision.reason_code),
        currency_decision.message, dict(currency_decision.measured),
      )
      return None
    currency_slot_held = True

  plan_on_stream = False

  async def _release_group_slot() -> None:
    # Once the plan is on the stream the reservation is what counts it until the
    # executor shows it: it is released only for a plan that never got there.
    if group_slot_held and not plan_on_stream:
      await release_group_slot(
        client, symbol=symbol, direction=str(match_for_plan.direction), setup_id=setup_id,
      )
    if currency_slot_held and not plan_on_stream:
      await release_currency_slot(
        client, symbol=symbol, direction=str(match_for_plan.direction), setup_id=setup_id,
      )

  try:
    setup_live = await load_setup(client, setup_id)
    if setup_live is None or setup_live.state in TERMINAL_STATES:
      await _release_group_slot()
      await _release_claims()
      log.info(
        "v8 publish aborted: setup is terminal symbol=%s setup_id=%s "
        "state=%s plan_id=%s",
        symbol,
        setup_id,
        None if setup_live is None else setup_live.state,
        plan.plan_id,
      )
      return None
    if setup_live.state in {PLAN_PUBLISHED, ARMED}:
      log.info(
        "v8 publish skipped: setup already published symbol=%s "
        "setup_id=%s state=%s plan_id=%s",
        symbol, setup_id, setup_live.state, plan.plan_id,
      )
      return plan.plan_id
    if setup_live.state != PLAN_BUILT:
      await transition_setup(
        client,
        setup_id,
        PLAN_BUILT,
        reason_code="v8_builder",
      )
    await publish_trade_plan(client, plan)
    plan_on_stream = True
    await sl60_observability.remember_geometry(client, plan.plan_id, gate_measured)
    if choch_step is not None:
      await _count_confirmed_entry(client, symbol, match, choch_step)
    await transition_setup(
      client, setup_id, PLAN_PUBLISHED, reason_code="v8_stream_publish",
    )
  except SetupLifecycleError:
    log.exception(
      "v8 plan publish blocked by setup lifecycle symbol=%s "
      "setup_id=%s plan_id=%s",
      symbol, setup_id, plan.plan_id,
    )
    await _release_group_slot()
    await _release_claims()
    return None
  except Exception as exc:
    await _release_group_slot()
    await _release_claims()
    log.exception(
      "v8 plan stream publish failed after thesis claim symbol=%s "
      "setup_id=%s plan_id=%s",
      symbol, setup_id, plan.plan_id,
    )
    await _record_v8_build_rejected(
      client,
      symbol,
      match,
      "v8_publish_exception",
      f"{type(exc).__name__}: {exc}",
      {"plan_id": plan.plan_id},
    )
    return None
  published_state = new_state(
    setup_id,
    CONFIRMATION_PUBLISHED,
    now=now_ts,
    episode_id=confirmation.zone_episode_id,
    zone_entered_at=(
      None if execution_state is None else execution_state.zone_entered_at
    ),
    last_inside_at=quote_ts,
    last_evaluated_m1_ts=(
      None if execution_state is None
      else execution_state.last_evaluated_m1_ts
    ),
    trigger_bar_ts=confirmation.bar_ts,
    trigger_pattern=confirmation.pattern,
    trigger_source=confirmation.source,
    trigger_consumed=True,
  )
  await _persist_v8_confirmation_phase(
    client,
    symbol,
    match,
    published_state,
    reason_code=(
      "m1_soft_confirmation"
      if confirmation.source == M1_RETEST
      else "entry_contract_satisfied"
    ),
    message="TradePlan V8 published inside the executable entry contract",
    evidence=evidence,
    metric="entry_contract_plan_published",
    status="candidate_published",
  )
  await increment_metric(client, "v8_plan_published", symbol=symbol)
  await _scalp_outcome(client, match, scalp_outcome.PLAN_PUBLISHED)
  if policy.level_reaction:
    await increment_metric(
      client,
      (
        "reaction_m1_stop_refinement_used"
        if confirmation.source == M1_RETEST
        else "reaction_non_m1_stop_used"
      ),
      symbol=symbol,
    )
  # Diagnostic only, changes no decision: the room the barrier leaves, in R of the stop the executor will really use and
  # against the ladder it will really place (the plan's own targets measured from the plan's reference entry), not Go's
  # technical targets.
  gate_measured.update(sizing_record)  # LOT1: the size the builder gave the plan, for the snapshot
  executable_room = None
  try:
    _pip = float(units.pip_size(symbol))
    _entry_ref = float(gate_measured["planned_stop_entry_price"])
    _stop = float(plan.stop.price)
    executable_room = assess_executable_room(
      target_room,
      executable_stop_pips=abs(_entry_ref - _stop) / _pip,
      technical_stop_pips=gate_measured.get("planned_base_stop_pips"),
      target_pips=[abs(float(target.price) - _entry_ref) / _pip for target in plan.targets],
    )
  except (KeyError, TypeError, ValueError, ZeroDivisionError):
    executable_room = None
  # Durable plan-time evidence (the lifecycle list below expires). Written once, never read back by admission or execution: a failure here
  # is counted and logged, it never blocks or undoes the plan that is already on the stream.
  try:
    await record_plan_snapshot(
      build_plan_snapshot(
        plan=plan,
        match=match,
        opportunity_id=opportunity_id_for_match_id(match.match_id),
        admitted_at=now_ts,
        gate_measured=gate_measured,
        target_room=target_room,
        executable_room=executable_room,
        spot=spot,
        executable_quote=entry_reference,
        execution_cost_pips=float(runtime_config.execution.policy.execution_cost_pips),
        pip_size=float(units.pip_size(symbol)),
      )
    )
  except Exception:
    log.exception("v8 plan snapshot not persisted plan_id=%s", plan.plan_id)
    await increment_metric(client, "plan_snapshot_failed", symbol=symbol)
  try:
    await live_gate.count_plan(client, symbol, risk_decision)
  except Exception:
    log.exception("plan_risk_tier counter failed plan_id=%s", plan.plan_id)
  await emit_lifecycle(
    client,
    "candidate_published",
    symbol=symbol,
    correlation_id=setup_id,
    timeframe=match.source_tf,
    reason_code="",
    message=f"TradePlan V8 published: {match.strategy} {match.direction}",
    measured={
      "plan_id": plan.plan_id,
      "thesis_id": plan.thesis_id,
      "entry_type": plan.entry.type,
      "stop_price": str(plan.stop.price),
      "targets": [str(target.price) for target in plan.targets],
      "confirmation_source": confirmation.source,
      "confirmation_bar_ts": confirmation.bar_ts,
      "zone_episode_id": confirmation.zone_episode_id,
      "executable_room": executable_room,
    },
  )
  if gate_measured.get("forming_card_deferred"):
    # PR-SL60b: the first leg rests farther behind the quote than ``execution.entry_risk.forming_card_max_distance_atr`` ATRs. A card now would announce a setup that is nowhere
    # near fillable and, an hour later, be edited to expired. Nothing is sent: a fill creates the root card (delivery's missing-root recovery) and an unfilled plan expires silently.
    log.info(
      "forming_card_deferred setup_id=%s plan_id=%s distance_atr=%s", setup_id, plan.plan_id, gate_measured.get("forming_card_distance_atr"),
    )
    await increment_metric(client, "forming_card_deferred", symbol=symbol)
    log.info("v8 plan published id=%s symbol=%s strategy=%s direction=%s entry_type=%s", plan.plan_id, symbol, match.strategy, match.direction, plan.entry.type)
    return plan.plan_id
  try:
    from app.autotrade.setup_card import (
      ensure_plan_published_root_card,
      schedule_deferred_root_card_ensure,
    )
    from aiogram.exceptions import TelegramRetryAfter

    # ensure (not just edit): a plan can reach this point without ever
    # having a root card -- scalping's own synchronous publish attempt is only
    # one of the ways a plan gets published here. The same match, once
    # persisted to strategy_matches, is also independently discovered and
    # published by this cycle's own arbitration on a later pass in the
    # same tick, bypassing publish_scalp_live() (and its card-ensure)
    # entirely. Live 2026-08-06: an HFS fill with zero Telegram card,
    # confirmed to have published via exactly this second path (own
    # publish_hfs_live call logged status=remained_watching; this
    # function then logged the actual publish moments later in the same
    # cycle). ensure_plan_published_root_card() creates the card if
    # missing or just refreshes Stop on an existing one either way.
    await ensure_plan_published_root_card(
      client, match, edit_fn=_forming_card_edit_fn,
    )
  except TelegramRetryAfter as exc:
    delay = float(getattr(exc, "retry_after", 5) or 5) + 1.0
    log.error(
      "v8 forming card flood-limited setup_id=%s plan_id=%s "
      "retry_after=%ss; scheduling deferred ensure",
      setup_id,
      plan.plan_id,
      getattr(exc, "retry_after", None),
    )
    await schedule_deferred_root_card_ensure(
      client, match, delay_seconds=delay,
    )
  except Exception:
    log.exception(
      "v8 forming card stop refresh failed setup_id=%s plan_id=%s",
      setup_id,
      plan.plan_id,
    )
    await schedule_deferred_root_card_ensure(
      client, match, delay_seconds=5.0,
    )
  log.info(
    "v8 plan published id=%s symbol=%s strategy=%s direction=%s entry_type=%s",
    plan.plan_id, symbol, match.strategy, match.direction, plan.entry.type,
  )
  return plan.plan_id


_TREND_SETUP_LABELS = {
  "pullback": "Trend Pullback",
  "breakout_continuation": "Breakout Continuation",
}
_TREND_MODE_LABELS = {
  "pullback": "auto_trend_pullback",
  "breakout_continuation": "auto_trend_breakout",
}


# The Go event is the complete technical decision; this string is what the
# status report shows where the Python regime classifier used to report.
_GO_OWNED_REGIME = "go_owned"


def _status_payload(
  *,
  symbol: str,
  event_ts: str,
  frames: dict[str, Any],
  spot: AutoTradeSpot | None,
  candidate_id: str | None,
  gate_source: str,
  strategy_match: StrategyMatch | None,
) -> dict[str, Any]:
  if strategy_match is not None:
    state = "candidate" if candidate_id is not None else "strategy_match_waiting"
    direction = strategy_match.direction
    reasons = strategy_match.reasons
  else:
    state = "go_owned"
    direction = None
    reasons = ("technical facts supplied by Go Analysis Engine",)
  selected_strategy = None
  selected_timeframe = None
  if strategy_match is not None and candidate_id is not None:
    selected_strategy = strategy_match.strategy
    selected_timeframe = strategy_match.source_tf
  return {
    "state": state,
    "symbol": symbol,
    "tf": EXECUTION_TIMEFRAME,
    "event_ts": event_ts,
    "checked_at": datetime.now(timezone.utc).isoformat(),
    "direction": direction,
    "spot_fresh": None if spot is None else spot.fresh,
    "candidate_id": candidate_id,
    "published": candidate_id is not None,
    "gate_source": gate_source,
    "selected_strategy": selected_strategy,
    "selected_timeframe": selected_timeframe,
    "selection_state": (
      "published"
      if candidate_id is not None
      else "matched_waiting_execution"
      if selected_strategy is not None
      else "no_match"
    ),
    "strategy_match": None if strategy_match is None else {
      "id": strategy_match.match_id,
      "strategy": strategy_match.strategy,
      "strategy_mode": strategy_match.strategy_mode,
      "direction": strategy_match.direction,
      "source_tf": strategy_match.source_tf,
      "event_ts": strategy_match.event_ts,
      "expires_at": strategy_match.expires_at,
    },
    "reasons": list(reasons),
    "frames": {
      timeframe: len(frame)
      for timeframe, frame in sorted(frames.items())
    },
    "regime": _GO_OWNED_REGIME,
  }


@dataclass(frozen=True)
class _AdmissionFailure:
  """Terse admission-time verdict for a scanner or private strategy intent."""

  reason_code: str
  terminal: bool
  message: str
  stage: str = "mode_check"
  measured: dict[str, Any] = field(default_factory=dict)


def static_admission_failure(match: StrategyMatch, *, symbol: str) -> _AdmissionFailure | None:
  """The admission checks that need no Redis state: execution enabled, StrategyMatch routing
  on, the strategy's own enable switch, the worker's symbol, the global confluence floor.
  Shared by the live cycle and the offline arbitration evaluation."""
  if not runtime_config.auto_algo.enabled:
    return _AdmissionFailure(
      reason_code="auto_trade_disabled",
      terminal=True,
      message="autonomous execution is disabled",
    )
  if not runtime_config.auto_algo.strategy_match_enabled:
    return _AdmissionFailure(
      reason_code="strategy_match_disabled",
      terminal=True,
      message="StrategyMatch routing is disabled",
    )
  if not _strategy_mode_enabled(match):
    return _AdmissionFailure(
      reason_code="strategy_disabled",
      terminal=True,
      message=f"{match.strategy} execution is disabled",
    )
  if match.symbol != symbol.upper():
    return _AdmissionFailure(
      reason_code="symbol_mismatch",
      terminal=True,
      message="intent symbol does not match worker symbol",
    )
  # The global confluence floor is the zone-reaction rubric's (touches, wick rejection, displacement grade, session). A scalp-lane
  # strategy (catalog m1_scalp trait) has no zone reaction and judges itself: its own detector, M1 confirmation, location and stop
  # book. Production 2026-11-05: all 7 Impulse Pullback opportunities since 28 Oct scored 1 star and were refused here.
  if not is_m1_scalp_match(match) and match.confluence < max(
    1, runtime_config.auto_algo.actionability.gates.min_confluence,
  ):
    return _AdmissionFailure(
      reason_code="confluence_below_minimum",
      terminal=True,
      message="strategy confluence is below the global minimum",
      measured={"confluence": match.confluence},
    )
  return None


async def _admit_strategy_intent_for_cycle(
  client: Any,
  intent: ExecutionIntent,
  match: StrategyMatch,
  *,
  spot: AutoTradeSpot | None,
) -> _AdmissionFailure | None:
  """Admit or reject a StrategyMatch intent before cross-engine arbitration.

  Returns ``None`` when the intent should enter arbitration (including the
  case where TradePlan already published a plan for it — TradePlan reconciles that itself).
  A returned _AdmissionFailure records why the intent must be filtered out;
  TradePlan's own hard gates (HTF veto, overlap, news, zone-split, limit-side,
  exposure) still run afterward if the intent is admitted and wins.
  """
  existing = await resolve_existing_v8_state(
    client,
    match,
    cycle_id=intent.cycle_id,
  )
  if existing.already_terminal:
    return _AdmissionFailure(
      reason_code=(
        existing.plan_state
        or existing.setup_state
        or "existing_v8_terminal"
      ),
      terminal=True,
      message="durable TradePlan lifecycle is already terminal",
      stage="publication_reconciliation",
      measured={"plan_id": existing.plan_id},
    )
  if existing.already_published:
    # the TradePlan runtime will reconcile the existing plan when it runs; admit as-is.
    return None
  return static_admission_failure(match, symbol=intent.symbol)


def _arbitration_followup(
  intent: ExecutionIntent,
  *,
  arbitration: ArbitrationResult,
  published_intent: ExecutionIntent | None,
  ordered_ids: set[str],
  attempted_intent_ids: set[str],
) -> tuple[str, str, str] | None:
  """Return only the arbitration evidence not already owned by a publisher.

  An attempted publisher records its exact final claim/stream result itself.
  Returning a generic follow-up for it would overwrite the material failure
  that the operator needs to diagnose.
  """
  if intent.intent_id in attempted_intent_ids:
    return None
  suppressed = intent.intent_id not in ordered_ids
  thesis_winner = arbitration.thesis_losers.get(intent.intent_id)
  reason_code = (
    "same_thesis_suppressed"
    if thesis_winner is not None
    else arbitration.reason_code
    if not arbitration.ordered
    else "another_intent_won"
    if published_intent is not None
    else "selected_direction_exhausted"
    if suppressed
    else "publication_attempt_failed"
  )
  status = "arbitration_suppressed" if suppressed else "waiting"
  message = (
    f"a better-ranked opportunity on the same thesis ({thesis_winner}) was selected"
    if thesis_winner is not None
    else "intent excluded by direction arbitration"
    if suppressed
    else "intent did not obtain final atomic publication ownership"
  )
  return status, reason_code, message


# Waiting reasons that belong to one intent's own entry state, never to the market or
# the account: a lower-ranked executable intent may still publish while this one waits.
# (required_limit_side_unavailable: its limit is not on a valid broker side of the
# quote. Not seen in 96 production hours; reached by code inspection and a unit test.)
_WAITING_RETEST_PUBLICATION_REASONS = frozenset({
  "required_limit_side_unavailable",
  "waiting_retest_entry_zone",
  "waiting_retest",
  "reaction_confirmation_handoff",
  "waiting_m1_retest",
  confirmed_entry.WAITING_REASON,
  "trigger_price_left_zone",
  "stale_m1_trigger_ignored",
  "entry_contract_satisfied",
})


async def _strategy_publication_result(
  client: Any,
  match: StrategyMatch,
  candidate_id: str | None,
) -> CandidatePublicationResult:
  """Translate the legacy publisher return into a fallback-safe result."""
  if candidate_id is not None:
    return CandidatePublicationResult.published(candidate_id)
  existing = await resolve_existing_v8_state(client, match)
  if existing.already_terminal:
    return CandidatePublicationResult.terminal_reject(
      existing.plan_state
      or existing.setup_state
      or "existing_v8_terminal"
    )
  if existing.already_published:
    return CandidatePublicationResult.published(existing.plan_id)
  raw = await client.get(route_outcome_key(match.symbol, match.match_id))
  try:
    snapshot = json.loads(
      raw.decode() if isinstance(raw, bytes) else str(raw)
    ) if raw else {}
  except (TypeError, ValueError, json.JSONDecodeError):
    snapshot = {}
  status = str(snapshot.get("status") or "")
  reason = str(snapshot.get("reason_code") or "publication_unavailable")
  retained = snapshot.get("retained")
  if status in {"blocked", "expired"} and retained is False:
    return CandidatePublicationResult.terminal_reject(reason)
  if reason == "duplicate_candidate":
    return CandidatePublicationResult.blocked("duplicate_candidate", reason)
  if reason == "duplicate_reaction":
    return CandidatePublicationResult.blocked("duplicate_reaction", reason)
  if reason.startswith("duplicate_thesis") or reason == "same_thesis_group_active":
    return CandidatePublicationResult.blocked("duplicate_thesis", reason)
  if reason in {"cycle_conflict", "conflict"}:
    return CandidatePublicationResult.blocked("cycle_conflict", reason)
  # publish returned None because the reaction is still waiting for its retest.
  # The old preflight kept this outside arbitration precisely so it wouldn't
  # suppress executable lower-ranked intents; TradePlan-cutover surfaces the same
  # semantics as a terminal reject so ranked fallback can still publish.
  if (
    status == "waiting"
    and retained is not False
    and reason in _WAITING_RETEST_PUBLICATION_REASONS
  ):
    return CandidatePublicationResult.terminal_reject(reason)
  return CandidatePublicationResult.blocked(
    "publication_unavailable", reason,
  )


async def _persist_idle_last_gate(
  client: Any,
  *,
  symbol: str,
  event_ts: str,
  spot: AutoTradeSpot | None,
) -> None:
  payload = {
    "state": "idle_no_match",
    "symbol": symbol.upper(),
    "tf": EXECUTION_TIMEFRAME,
    "event_ts": event_ts,
    "checked_at": datetime.now(timezone.utc).isoformat(),
    "gate_source": "idle_no_match",
    "published": False,
    "candidate_id": None,
    "tracked_strategy_matches": [],
    "published_candidate_ids": [],
    "published_candidate": None,
    "selected_strategy": None,
    "selected_timeframe": None,
    "selection_state": "no_match",
    "reasons": ["no leftover StrategyMatch"],
    "spot_fresh": None if spot is None else spot.fresh,
    "arbitration": {
      "reason_code": "no_intent",
      "intent_count": 0,
      "arbitrable_intent_ids": [],
      "ordered_intent_ids": [],
      "suppressed_intent_ids": [],
      "winner_intent_id": None,
    },
  }
  encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True)
  await client.set(
    "auto_trade:last_gate",
    encoded,
    ex=WORKER_SNAPSHOT_TTL_SECONDS,
  )
  await client.set(
    f"auto_trade:last_gate:{symbol.upper()}",
    encoded,
    ex=WORKER_SNAPSHOT_TTL_SECONDS,
  )


def _reconcile_go_match_projection(
  matches: list[StrategyMatch],
  live_ids: frozenset[str],
) -> tuple[list[StrategyMatch], list[StrategyMatch]]:
  """Project Go's current live book onto the retained match cache.

  Kafka arbitration can arrive after the opportunity has disappeared from Go's
  rebuilt book (most commonly across an engine restart).  Keeping that match
  marked ``winner`` leaves a misleading executable-looking projection in
  Redis, even though the execution fence correctly refuses it.  Retain the
  record for audit/history, but make the withdrawal explicit and return only
  currently live matches to the execution path.
  """
  projected: list[StrategyMatch] = []
  executable: list[StrategyMatch] = []
  for match in matches:
    opportunity_id = opportunity_id_for_match_id(match.match_id)
    if opportunity_id in live_ids:
      projected.append(match)
      executable.append(match)
      continue
    stale = replace(
      match,
      arbitration_status="suppressed",
      arbitration_reason_code="go_opportunity_not_live",
    )
    projected.append(stale)
  return projected, executable


async def _restore_reappeared_go_arbitration(
  client: Any,
  matches: list[StrategyMatch],
) -> list[StrategyMatch]:
  """Restore a cached Go decision when a previously withdrawn ID returns."""
  restored: list[StrategyMatch] = []
  valid_statuses = {"winner", "suppressed", "conflict_held", "uncontested"}
  for match in matches:
    if match.arbitration_reason_code != "go_opportunity_not_live":
      restored.append(match)
      continue
    raw = await client.get(
      go_arbitration_key(match.symbol, opportunity_id_for_match_id(match.match_id)),
    )
    try:
      payload = json.loads(raw) if raw else {}
    except (TypeError, ValueError, json.JSONDecodeError):
      payload = {}
    status = payload.get("status")
    if status not in valid_statuses:
      restored.append(match)
      continue
    restored.append(replace(
      match,
      arbitration_status=status,
      arbitration_reason_code=payload.get("reason_code"),
    ))
  return restored


async def _advance_excursions(client: Any, source: RedisOHLCSource, symbol: str) -> None:
  """Fold the newly closed M1 bars into the excursion of each open trade (app.autotrade.excursion). Failures are logged and counted, never raised."""
  try:
    from app.autotrade import excursion

    async def _bars():
      return excursion.bars_from_frame(await source.window(symbol, EXECUTION_TIMEFRAME, excursion.CATCH_UP_BARS))

    await excursion.advance(client, symbol, _bars)
  except Exception:
    log.exception("excursion advance hook failed symbol=%s", symbol)


async def _handle_event(
  data: object,
  *,
  source: RedisOHLCSource | None = None,
  client: Any | None = None,
  ready_match_id: str | None = None,
) -> None:
  parsed = _parse_bar_event(data)
  if parsed is None:
    return None
  symbol, timeframe, event_ts = parsed
  if timeframe != EXECUTION_TIMEFRAME or symbol not in _symbols():
    return None

  client = client or redis_state.get_client()
  source = source or RedisOHLCSource(client)
  # MFE/MAE of every open algo_auto trade: one SMEMBERS when nothing is open; it never raises into the trading path.
  await _advance_excursions(client, source, symbol)
  spot = await _load_spot(client, symbol)
  live_matches = await _load_strategy_matches(client, symbol)
  # Go is the sole automatic technical-opportunity producer. This filter is
  # applied even for a ready-stream wake-up: no non-Go match can enter
  # through the explicit-match path.
  live_matches = [
    item for item in live_matches
    if GO_ORIGIN_TAG in item.tags
  ]
  # Execute only what Go still holds live. Go rebuilds its book under the
  # current rules on every restart, so an old event it would no longer
  # create (for example a sliver zone from before a rule change) is absent
  # from its published set. An unavailable set fails open, but a verified
  # live set also reconciles the retained projection so a stale winner cannot
  # remain looking executable in Redis.
  if live_matches:
    live_ids = await go_live_opportunity_ids(client, symbol)
    if live_ids is not None:
      original_projection = live_matches
      projected, live_matches = _reconcile_go_match_projection(
        live_matches, live_ids,
      )
      live_matches = await _restore_reappeared_go_arbitration(
        client, live_matches,
      )
      restored_by_id = {
        item.match_id: item for item in live_matches
      }
      projected = [
        restored_by_id.get(item.match_id, item) for item in projected
      ]
      if projected != original_projection:
        now = int(datetime.now(timezone.utc).timestamp())
        await client.set(
          strategy_matches_key(symbol),
          serialize_matches(projected),
          ex=max(60, max(item.expires_at for item in projected) - now),
        )
  if ready_match_id is not None:
    live_matches = [
      item for item in live_matches
      if item.match_id == ready_match_id
    ]
  # PR-SW1: the HTF swing plan is its own book. Its matches leave the set here, before arbitration, admission and exposure, so the intraday cycle below is exactly
  # what it would be without them. With the strategy disabled nothing here runs.
  if swing_settings(runtime_config).enabled:
    await swing_cards.process_swing_stages(client, symbol)
  swing_matches = [item for item in live_matches if swing_lane.is_swing_match(item)]
  if swing_matches:
    live_matches = [item for item in live_matches if not swing_lane.is_swing_match(item)]
    await swing_lane.handle_swing_matches(
      client, symbol, spot, swing_matches, now=int(datetime.now(timezone.utc).timestamp()),
    )
  if not live_matches:
    await _persist_idle_last_gate(
      client, symbol=symbol, event_ts=event_ts, spot=spot,
    )
    return None

  # The Go event is the complete technical decision: do not call Python
  # regime, range, trendline, or scalp detectors on this path, and do not
  # let live_matches (see above) ever carry a non-Go match
  # here. OHLC is still loaded, same as the Python path (production
  # finding 2026-09-28: skipping it silently turned the execution-time
  # opposing-barrier/target-room recheck below into a no-op for every
  # Go-origin match, for lack of anything to check against) - this is the
  # "retain execution-time... risk... checks" case, not a second
  # technical-production source: nothing here builds a candidate, it only
  # rechecks whether Go's own confirmed geometry is already contained in a
  # standing opposing zone before letting it publish.
  frames = await _load_frames(source, symbol)
  # Every live match competes in arbitration: same-thesis opportunities are
  # resolved best-first there, not merged or first-come here.
  strategy_matches = list(live_matches)
  strategy_match = select_primary(strategy_matches)
  observed_gate_source = (
    "multi_strategy_match"
    if len(strategy_matches) > 1
    else "scanner_strategy_match"
    if live_matches
    else "private_ohlc"
  )
  spot_price = spot.price if spot is not None and spot.fresh else None
  strategy_candidate_ids: list[str] = []
  published_match: StrategyMatch | None = None
  published_intent: ExecutionIntent | None = None
  attempted_intent_ids: set[str] = set()
  intents: list[ExecutionIntent] = []
  intent_matches: dict[str, StrategyMatch] = {}
  intent_subjects: dict[str, Any] = {}
  arbitrable: list[ExecutionIntent] = []
  arbitration = arbitrate_execution_intents([])
  if strategy_matches:
    execution_inst = instrument_geometry.instrument_runtime(symbol)
    for routed_match in strategy_matches:
      intent_id = f"strategy:{routed_match.match_id}"
      intent_matches[intent_id] = routed_match
      group_id = _strategy_group_id(routed_match)
      tradable = bool(spot is not None and spot.fresh)
      if tradable:
        choch_ready = await _choch_entry_executable(client, routed_match, spot, symbol, execution_inst)
        tradable = choch_ready if choch_ready is not None else _execution_quote_access(routed_match, spot, symbol, execution_inst)[1]
      intent = execution_intent_for_match(
        routed_match,
        symbol=symbol,
        spot_price=spot_price,
        proposed_group_id=group_id,
        cycle_id=str(event_ts or ""),
        # Only an intent whose executable quote is inside its entry contract can
        # publish this cycle; the rest merely wait for a retest and must not
        # create a BUY-vs-SELL conflict with one that can.
        executable_now=bool(tradable),
      )
      intents.append(intent)
      intent_subjects[intent_id] = routed_match
    arbitrable: list[ExecutionIntent] = []
    for intent in intents:
      routed_match = intent_matches.get(intent.intent_id)
      if routed_match is not None:
        failure = await _admit_strategy_intent_for_cycle(
          client,
          intent,
          routed_match,
          spot=spot,
        )
        if failure is None:
          arbitrable.append(intent)
          continue
        status = "blocked" if failure.terminal else "waiting"
        await record_route_outcome(
          client,
          routed_match,
          stage=failure.stage,  # type: ignore[arg-type]
          status=status,  # type: ignore[arg-type]
          reason_code=failure.reason_code,
          message=failure.message,
          measured=failure.measured,
          retained=not failure.terminal,
          signal_source=intent.source,
          publish_status=failure.terminal,
        )
        if failure.terminal:
          await _scalp_outcome(
            client, routed_match, scalp_outcome.ADMISSION_REJECTED, failure.reason_code,
          )
          setup = await load_setup(client, routed_match.match_id)
          next_state = (
            None
            if setup is None
            else terminal_state_for_preflight_failure(setup.state)
          )
          if setup is not None and next_state is not None:
            try:
              await transition_setup(
                client,
                routed_match.match_id,
                next_state,
                reason_code=failure.reason_code,
              )
              await emit_lifecycle(
                client,
                next_state,
                symbol=routed_match.symbol,
                match_id=routed_match.match_id,
                correlation_id=routed_match.match_id,
                timeframe=routed_match.source_tf,
                reason_code=failure.reason_code,
                message=failure.message,
                publish_status=True,
              )
            except SetupLifecycleError:
              log.exception(
                "terminal admission lifecycle transition failed "
                "symbol=%s setup_id=%s reason=%s",
                symbol,
                routed_match.match_id,
                failure.reason_code,
              )
          await _consume_strategy_match(client, symbol, routed_match)
    # Go owns every technical opportunity. Algo Bot owns execution policy, so
    # arbitration runs only after freshness, quote and route admission have
    # removed stale/non-executable opportunities from the decision set. Go's
    # full-book arbitration remains provenance telemetry; it cannot veto a
    # fresh executable intent with an old technical opportunity.
    gates = runtime_config.auto_algo.actionability.scanner_gates
    arbitration = arbitrate_execution_intents(
      arbitrable,
      conflict_margin_quality=float(gates.conflict_margin_quality),
      quality_ranking=bool(gates.quality_ranking),
    )

    published_match: StrategyMatch | None = None
    published_intent: ExecutionIntent | None = None
    attempted_intent_ids: set[str] = set()
    cycle_id = str(event_ts or "")

    async def publish_ranked_intent(
      intent: ExecutionIntent,
    ) -> CandidatePublicationResult:
      nonlocal published_match
      nonlocal published_intent

      attempted_intent_ids.add(intent.intent_id)
      published = None
      publication_result: CandidatePublicationResult | None = None
      routed_match = intent_matches.get(intent.intent_id)
      if routed_match is not None:
        route_lock = (
          f"auto_trade:route_lock:{symbol.upper()}:{routed_match.match_id}"
        )
        route_lock_token = await acquire_owned_lock(
          client, route_lock, ttl=30,
        )
        if route_lock_token is None:
          await record_route_outcome(
            client,
            routed_match,
            stage="candidate_claim",
            status="waiting",
            reason_code="route_evaluation_in_progress",
            message="another worker is evaluating this exact match",
            retained=True,
            publish_status=False,
          )
          publication_result = CandidatePublicationResult.blocked(
            "route_in_progress",
          )
          return publication_result
        try:
          # TradePlan V8 is the only autonomous order path (docs/execution.md).
          published = await _publish_trade_plan_v8(
            client,
            symbol,
            spot,
            routed_match,
            regime=_GO_OWNED_REGIME,
            frames=frames,
          )
        finally:
          await release_owned_lock(client, route_lock, route_lock_token)
        if published is not None:
          strategy_candidate_ids.append(published)
          published_match = routed_match
          await record_route_outcome(
            client,
            routed_match,
            stage="stream_publish",
            status="candidate_published",
            reason_code="candidate_published",
            message="selected strategy candidate published atomically",
            candidate_id=published,
            group_id=intent.proposed_group_id,
            retained=False,
            arbitration_reason_code="selected_for_publication",
            publication_reason_code="candidate_published",
            winner_intent_id=intent.intent_id,
            signal_source=intent.source,
            publish_status=False,
          )
        publication_result = await _strategy_publication_result(
          client, routed_match, published,
        )
      if publication_result is None:
        publication_result = CandidatePublicationResult.blocked(
          "publication_unavailable",
        )
      if publication_result.candidate_id is not None:
        published_intent = intent
      return publication_result

    cycle_publication_result: CandidatePublicationResult | None = None
    if arbitration.ordered:
      cycle_publication_result = await publish_ranked_cycle(
        client,
        symbol=symbol,
        cycle_id=cycle_id,
        ordered=arbitration.ordered,
        publisher=publish_ranked_intent,
      )
      if (
        not attempted_intent_ids
        and cycle_publication_result.status
          in {"route_in_progress", "cycle_conflict"}
      ):
        top = arbitration.ordered[0]
        attempted_intent_ids.add(top.intent_id)
        routed_top = intent_matches.get(top.intent_id)
        status = (
          "waiting"
          if cycle_publication_result.status == "route_in_progress"
          else "duplicate_suppressed"
        )
        reason_code = (
          "route_evaluation_in_progress"
          if cycle_publication_result.status == "route_in_progress"
          else "cycle_conflict"
        )
        message = (
          "another worker owns publication arbitration for this cycle"
          if cycle_publication_result.status == "route_in_progress"
          else "this closed-bar cycle already has a publication owner"
        )
        existing_cycle_owner = await client.get(
          autonomous_cycle_owner_key(symbol, cycle_id)
        )
        winner_intent_id = parse_cycle_owner_intent_id(existing_cycle_owner)
        if routed_top is not None:
          await record_route_outcome(
            client,
            routed_top,
            stage="candidate_claim",
            status=status,  # type: ignore[arg-type]
            reason_code=reason_code,
            message=message,
            retained=True,
            winner_intent_id=winner_intent_id,
            publish_status=False,
          )
    arbitrable_ids = {item.intent_id for item in arbitrable}
    ordered_ids = {item.intent_id for item in arbitration.ordered}
    for intent in intents:
      if (
        intent.intent_id not in arbitrable_ids
        or (
          published_intent is not None
          and intent.intent_id == published_intent.intent_id
        )
        or intent.intent_id in attempted_intent_ids
      ):
        continue
      followup = _arbitration_followup(
        intent,
        arbitration=arbitration,
        published_intent=published_intent,
        ordered_ids=ordered_ids,
        attempted_intent_ids=attempted_intent_ids,
      )
      if followup is None:
        continue
      status, reason_code, message = followup
      routed_match = intent_matches.get(intent.intent_id)
      if routed_match is not None:
        await record_route_outcome(
          client,
          routed_match,
          stage="arbitration",
          status=status,  # type: ignore[arg-type]
          reason_code=reason_code,
          message=message,
          retained=True,
          arbitration_reason_code=reason_code,
          winner_intent_id=(
            None if published_intent is None else published_intent.intent_id
          ),
          signal_source=intent.source,
          publish_status=False,
        )
  candidate_ids = list(strategy_candidate_ids)
  candidate_id = candidate_ids[0] if candidate_ids else None
  gate_source = (
    published_intent.source
    if published_intent is not None
    else observed_gate_source
  )
  status_strategy_match = (
    published_match
    if candidate_id is not None
    else strategy_match
  )
  payload = _status_payload(
    symbol=symbol,
    event_ts=event_ts,
    frames=frames,
    spot=spot,
    candidate_id=candidate_id,
    gate_source=gate_source,
    strategy_match=status_strategy_match,
  )
  payload["tracked_strategy_matches"] = [
    {
      "id": item.match_id,
      "strategy": item.strategy,
      "family": item.family,
      "direction": item.direction,
      "range_id": item.range_id,
    }
    for item in strategy_matches
  ]
  payload["published_candidate_ids"] = candidate_ids
  payload["published_candidate"] = (
    None
    if published_intent is None
    else {
      "winner_intent_id": published_intent.intent_id,
      "candidate_id": candidate_id,
      "source_strategy": published_intent.strategy,
      "signal_source": published_intent.source,
      "family": published_intent.family,
      "direction": published_intent.direction,
      "timeframe": published_intent.timeframe,
      "group_id": published_intent.proposed_group_id,
    }
  )
  payload["arbitration"] = {
    "reason_code": arbitration.reason_code,
    "intent_count": len(intents),
    "arbitrable_intent_ids": [item.intent_id for item in arbitrable],
    "ordered_intent_ids": [
      item.intent_id for item in arbitration.ordered
    ],
    "suppressed_intent_ids": [
      item.intent_id for item in arbitration.suppressed
    ],
    "winner_intent_id": (
      None if published_intent is None else published_intent.intent_id
    ),
  }
  encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True)
  await client.set(
    "auto_trade:last_gate",
    encoded,
    ex=WORKER_SNAPSHOT_TTL_SECONDS,
  )
  await client.set(
    f"auto_trade:last_gate:{symbol}",
    encoded,
    ex=WORKER_SNAPSHOT_TTL_SECONDS,
  )
  log.info(
    "ApexVoid Algo cycle symbol=%s source=%s state=%s direction=%s candidate=%s",
    symbol,
    gate_source,
    payload["state"],
    payload["direction"] or "-",
    candidate_id[:12] if candidate_id else "-",
  )


PUBLISH_STATUS_EXECUTION_HANDOFF_CREATED = "execution_handoff_created"
# Compat alias — older call sites / tests still reference PUBLISHED.
PUBLISH_STATUS_PUBLISHED = PUBLISH_STATUS_EXECUTION_HANDOFF_CREATED
PUBLISH_STATUS_REMAINED_WATCHING = "remained_watching"
PUBLISH_STATUS_INVALIDATED = "invalidated"
PUBLISH_STATUS_REJECTED = "rejected"
