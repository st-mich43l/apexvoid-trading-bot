"""PR-SW1: the HTF swing lane: from an executable swing match to a TradePlan, and the book's own exposure rule.

The lane bypasses the intraday geometry altogether (stop envelope, RC-1 refinement, deep-entry cut, fixed-R ladder, room gate, XAU 60/20/20 ladder and risk leg,
scalp ladders and the M1 in-zone wait): the Analysis Engine's technical entry zone, stop and targets are the plan. What stays shared is the lifecycle (setup
states, thesis claim, cancel tombstone, F1 reaction freshness, publication) and the executor contract.

- Entry: two 50/50 limit legs, at the zone's proximal edge and midpoint. A quote already inside the zone fills the first leg at market; a quote already past the
  midpoint is one market entry; a quote beyond the zone's far edge waits.
- Risk: fixed 2% of equity at the stop measured from the worst fill (the proximal edge). No equity table, multiplier or risk leg. The executor floors the lots.
- Exposure: the swing book neither blocks nor is blocked by the intraday book. At most one swing group per symbol until it closes or carries no more risk.
"""
from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.autotrade import swing_narrative
from app.autotrade.active_exposure import SWING_PLAN_IDS_KEY
from app.autotrade.swing_config import SwingSettings, swing_settings
from app.autotrade.trade_plan import (
  ENTRY_TYPE_LIMIT_LADDER,
  ENTRY_TYPE_MARKET,
  ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
  ORDER_TYPE_LIMIT,
  ORDER_TYPE_MARKET,
  TradePlan,
  TradePlanAnalysis,
  TradePlanEntry,
  TradePlanEntryLeg,
  TradePlanError,
  TradePlanExecutionPolicy,
  TradePlanManagement,
  TradePlanProvenance,
  TradePlanRisk,
  TradePlanSizing,
  TradePlanSourceStructure,
  TradePlanStop,
  TradePlanTarget,
)

log = logging.getLogger(__name__)

STRATEGY_NAME = "HTF Swing"
M5_SECONDS = 300
MINIMUM_LOTS = Decimal("0.01")
BE_BUFFER_TICKS = 6
# A published plan the executor has not reported yet counts as the swing group for this long past its entry expiry.
_UNSEEN_GRACE_SECONDS = 300
_GROUP_TTL_SECONDS = 14 * 86400

# Refusal / wait reason codes.
SWING_GROUP_ACTIVE = "swing_group_active"
VOLUME_BELOW_MIN = "volume_below_min"
EQUITY_UNAVAILABLE = "account_equity_unavailable"
QUOTE_BEYOND_ZONE = "swing_quote_beyond_zone"
RAN_AWAY = "ran_away"


def group_key(symbol: str) -> str:
  return f"swing:group:{symbol.upper()}"


def is_swing_match(match: Any) -> bool:
  return str(getattr(match, "strategy", "") or "") == STRATEGY_NAME


class SwingPlanRejected(Exception):
  """A swing plan that cannot be built. ``wait`` = true keeps the setup (the next cycle may build it); false ends it."""

  def __init__(self, reason_code: str, message: str, measured: Mapping[str, Any] | None = None, *, wait: bool = False):
    super().__init__(f"{reason_code}: {message}")
    self.reason_code = reason_code
    self.message = message
    self.measured = dict(measured or {})
    self.wait = wait


@dataclass(frozen=True)
class EntryDraft:
  type: str
  legs: tuple[tuple[Decimal, Decimal, str | None], ...]  # (price, volume ratio, order type)
  order_price: Decimal | None
  distribution: str


@dataclass(frozen=True)
class SwingDraft:
  """The built plan and what the card, the snapshot and the owner report need from the build."""

  plan: TradePlan
  stop_pips: float
  lots: Decimal
  risk_percent: Decimal
  risk_amount: float
  targets_r: tuple[tuple[Decimal, float, str, str], ...]  # price, R from the worst fill, label, source


def _decimal(value: float, digits: int) -> Decimal:
  return Decimal(str(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def plan_entry(direction: str, *, zone_low: float, zone_high: float, stop: float, bid: float, ask: float, digits: int) -> EntryDraft:
  """The two legs at the zone's proximal edge and midpoint, adapted to where the executable quote already is."""
  buy = direction == "BUY"
  proximal, distal = (zone_high, zone_low) if buy else (zone_low, zone_high)
  middle = (zone_low + zone_high) / 2.0
  quote = ask if buy else bid
  if (quote <= stop) if buy else (quote >= stop):
    raise SwingPlanRejected("structure_invalidated_before_entry", f"quote {quote} is beyond the technical stop {stop}", {"quote": quote, "stop": stop})
  if (quote < distal) if buy else (quote > distal):
    raise SwingPlanRejected(
      QUOTE_BEYOND_ZONE, f"quote {quote} is beyond the far edge {distal} of the entry zone; waiting for it to come back", {"quote": quote}, wait=True,
    )
  p, m, q = _decimal(proximal, digits), _decimal(middle, digits), _decimal(quote, digits)
  half = Decimal("0.5")
  outside = (quote > proximal) if buy else (quote < proximal)
  if outside:
    return EntryDraft(ENTRY_TYPE_LIMIT_LADDER, ((p, half, ORDER_TYPE_LIMIT), (m, half, ORDER_TYPE_LIMIT)), None, "zone_scale")
  midpoint_still_rests = (m < q) if buy else (m > q)
  if midpoint_still_rests:
    return EntryDraft(
      ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE, ((q, half, ORDER_TYPE_MARKET), (m, half, ORDER_TYPE_LIMIT)), None, "zone_scale",
    )
  return EntryDraft(ENTRY_TYPE_MARKET, (), q, "single")


def close_ratios(count: int, table: Mapping[int, tuple[float, ...]]) -> tuple[Decimal, ...]:
  shares = table.get(count)
  if shares is None:
    raise SwingPlanRejected("swing_target_count_unsupported", f"no close ratios for {count} targets", {"targets": count})
  ratios = [Decimal(str(v)) for v in shares]
  ratios[-1] = Decimal("1") - sum(ratios[:-1], Decimal("0"))
  return tuple(ratios)


def swing_lots(*, equity: float, risk_percent: Decimal, stop_pips: float, pip_value_per_lot: float) -> Decimal:
  """equity x risk / (stop pips x pip value), floored to 0.01 lot. Never rounded up."""
  raw = float(equity) * float(risk_percent) / 100.0 / (float(stop_pips) * float(pip_value_per_lot))
  return Decimal(math.floor(raw * 100.0 + 1e-9)) / Decimal(100)


def build_swing_plan(
  match: Any,
  *,
  bid: float,
  ask: float,
  account_equity: float | None,
  pip_size: float,
  pip_value_per_lot: float,
  price_digits: int,
  max_volume: int,
  max_spread_ticks: int,
  ratio_table: Mapping[int, tuple[float, ...]],
  settings: SwingSettings,
  entry_expires_at: int,
  now: int,
  risk_scale: Decimal = Decimal("1"),
  risk_tags: tuple[str, ...] = (),
) -> SwingDraft:
  """Pure: the TradePlan of one executable swing match, or a SwingPlanRejected."""
  swing = match.swing
  if not isinstance(swing, Mapping) or swing.get("stage") != "executable":
    raise SwingPlanRejected("swing_context_missing", "the match carries no executable swing analysis")
  d1, h4, m30, m5 = swing["d1"], swing["h4"], swing["m30"], swing["m5"]
  direction = str(match.direction)
  buy = direction == "BUY"
  stop_value = float(swing["stop"])
  draft = plan_entry(
    direction, zone_low=float(m30["zone_low"]), zone_high=float(m30["zone_high"]), stop=stop_value, bid=bid, ask=ask, digits=price_digits,
  )
  stop = _decimal(stop_value, price_digits)
  entry_prices = [price for price, _, _ in draft.legs] or [draft.order_price]
  worst = max(entry_prices) if buy else min(entry_prices)
  pip = Decimal(str(pip_size))
  stop_pips = float(abs(worst - stop) / pip)
  if not stop_pips > 0:
    raise SwingPlanRejected("degenerate_stop", "stop sits at the entry")

  technical = [(_decimal(float(t["price"]), price_digits), str(t.get("label") or ""), str(t.get("source") or "")) for t in swing.get("targets") or []]
  if not technical:
    raise SwingPlanRejected("no_technical_targets", "the swing opportunity carries no targets")
  quote = Decimal(str(ask if buy else bid))
  first = technical[0][0]
  if (quote >= first) if buy else (quote <= first):
    raise SwingPlanRejected(RAN_AWAY, f"price already reached the first target {first}", {"quote": float(quote), "target": float(first)})
  ratios = close_ratios(len(technical), ratio_table)
  targets = tuple(
    TradePlanTarget(target_id=f"TP{index + 1}", type="absolute", price=price, close_ratio=ratio)
    for index, ((price, _, _), ratio) in enumerate(zip(technical, ratios))
  )

  if account_equity is None or account_equity <= 0:
    raise SwingPlanRejected(EQUITY_UNAVAILABLE, "account equity is unavailable; the 2% size cannot be computed", wait=True)
  lots = swing_lots(equity=account_equity, risk_percent=settings.risk_percent, stop_pips=stop_pips, pip_value_per_lot=pip_value_per_lot)
  if lots < MINIMUM_LOTS:
    raise SwingPlanRejected(
      VOLUME_BELOW_MIN, f"2% of equity {account_equity:.2f} cannot buy 0.01 lot with a {stop_pips:.0f} pip stop",
      {"equity": account_equity, "stop_pips": stop_pips},
    )
  risk_percent = settings.risk_percent
  if risk_scale != 1:
    # GATE1: the swing lane follows the tiers like every Auto plan; only the size moves, and never below the minimum lot (the refusal above is judged at the full 2%).
    from app.autotrade.live_gate import floor_percent_to_min_lot

    risk_percent, _ = floor_percent_to_min_lot(
      settings.risk_percent * risk_scale, equity=account_equity, stop_pips=stop_pips, pip_value_per_lot=pip_value_per_lot,
    )
    lots = max(MINIMUM_LOTS, swing_lots(equity=account_equity, risk_percent=risk_percent, stop_pips=stop_pips, pip_value_per_lot=pip_value_per_lot))
  risk_amount = float(lots) * stop_pips * float(pip_value_per_lot)

  legs = tuple(
    TradePlanEntryLeg(leg_id=f"L{index + 1}", price=price, volume_ratio=ratio, order_type=order_type)
    for index, (price, ratio, order_type) in enumerate(draft.legs)
  )
  tolerance = Decimal(str(settings.max_stop_tolerance_pips)) * pip
  scale = draft.type == ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE
  entry = TradePlanEntry(
    type=draft.type,
    expires_at=entry_expires_at,
    zone_low=_decimal(float(m30["zone_low"]), price_digits) if scale else None,
    zone_high=_decimal(float(m30["zone_high"]), price_digits) if scale else None,
    price_side=("ask" if buy else "bid") if scale else None,
    order_price=draft.order_price,
    legs=legs,
    max_spread_ticks=max_spread_ticks,
    max_slippage_ticks=10,
    # Measured from the worst fill the 2% is sized on. For the resting ladder that is the proximal edge; for a market first leg it is the quote,
    # so a price that runs back toward the edge before submission waits instead of filling a larger risk.
    max_stop_distance=abs(worst - stop) + tolerance,
  )
  structure_id = str(swing["poi_id"])
  valid_until = int(swing.get("valid_until") or match.expires_at)
  confirmation_ts = int(m5["confirmation_time"])
  plan = TradePlan(
    plan_id=f"v8:{match.match_id}",
    thesis_id=match.thesis_id,
    setup_id=match.match_id,
    symbol=match.symbol,
    created_at=match.issued_at,
    expires_at=valid_until,
    analysis=TradePlanAnalysis(
      strategy=match.strategy,
      strategy_family=match.family,
      direction=direction,
      context_timeframes=("D1", "H4", "M30"),
      formation_timeframe="M30",
      confirmation_timeframe="M5",
      formation_bar_ts=int(m30["choch_time"]),
      confirmation_bar_ts=confirmation_ts,
      score=float(match.quality_overall or 0.0),
      confluence=int(match.confluence),
      bias=str(d1["bias"]),
      regime="go_owned",
      reasons=tuple(match.reasons),
      tags=tuple(match.tags) + tuple(risk_tags),
    ),
    source_structure=TradePlanSourceStructure(
      structure_id=structure_id,
      kind="htf_swing",
      timeframe="H4",
      low=_decimal(float(h4["low"]), price_digits),
      high=_decimal(float(h4["high"]), price_digits),
      invalidation_price=_decimal(float(swing["invalidation"]), price_digits),
    ),
    entry=entry,
    stop=TradePlanStop(
      type="absolute", price=stop, source="htf_swing_technical", structure_id=structure_id,
      reason="H4 point of interest / M30 protected swing plus the noise buffer (published by the Analysis Engine)",
    ),
    targets=targets,
    risk=TradePlanRisk(
      risk_percent=risk_percent, risk_multiplier=Decimal("1.0"), max_volume=max_volume, max_group_risk_percent=settings.risk_percent,
    ),
    management=TradePlanManagement(
      be_after_target_id=targets[0].target_id if len(targets) > 1 else None, be_buffer_ticks=BE_BUFFER_TICKS, never_worsen_stop=True,
    ),
    execution_policy=TradePlanExecutionPolicy(
      allow_market=draft.type in {ENTRY_TYPE_MARKET, ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE},
      allow_limit=draft.type in {ENTRY_TYPE_LIMIT_LADDER, ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE},
      allow_partial_fill=True,
      cancel_on_expiry=True,
    ),
    provenance=TradePlanProvenance(
      analysis_engine_version="", market_map_id="", config_fingerprint="", confirmation_source="htf_swing_m5", confirmation_bar_ts=confirmation_ts,
    ),
    sizing=TradePlanSizing(
      mode="risk", table_version="owner_equity_v1", entry_distribution=draft.distribution,
      leg_ratios=tuple(leg.volume_ratio for leg in legs),
    ),
    exposure_lane="swing",
  )
  try:
    plan.validate()
  except TradePlanError as exc:
    raise SwingPlanRejected("trade_plan_invalid", str(exc)) from exc
  risk_per_lot = abs(worst - stop)
  targets_r = tuple(
    (price, round(float(abs(price - worst) / risk_per_lot), 2), label, source) for price, label, source in technical
  )
  return SwingDraft(
    plan=plan, stop_pips=round(stop_pips, 1), lots=lots, risk_percent=risk_percent, risk_amount=round(risk_amount, 2), targets_r=targets_r,
  )


def _text(raw: Any) -> str:
  return raw.decode() if isinstance(raw, bytes) else str(raw)


def _payload(state: Mapping[str, Any], snake: str, pascal: str) -> Any:
  return state.get(snake) if state.get(snake) is not None else state.get(pascal)


def group_is_active(record: Mapping[str, Any], state: Mapping[str, Any] | None, *, now: int) -> bool:
  """Whether the recorded swing group still occupies the book: pending or open with risk left."""
  if state is None:
    return now <= int(record.get("entry_expires_at") or 0) + _UNSEEN_GRACE_SECONDS
  stage = str(_payload(state, "stage", "Stage") or "").lower()
  group_stage = str(_payload(state, "group_stage", "GroupStage") or "").lower()
  if stage == "closed" or group_stage in {"closed", "rejected", "expired", "cancelled", "failed"}:
    return False
  booked = _payload(state, "highest_booked_target_index", "HighestBookedTargetIndex")
  stop = _payload(state, "current_stop", "CurrentStop")
  fill = _payload(state, "group_weighted_fill_price", "GroupWeightedFillPrice") or _payload(state, "entry_fill_price", "EntryFillPrice")
  direction = str(_payload(state, "direction", "Direction") or "").upper()
  try:
    risk_free = (
      int(booked) >= 0 and float(stop) > 0 and float(fill) > 0
      and (float(stop) >= float(fill) if direction == "BUY" else float(stop) <= float(fill))
    )
  except (TypeError, ValueError):
    risk_free = False
  return not risk_free


async def _runtime_state(client: Any, plan_id: str) -> dict | None:
  raw = await client.get(f"execution:plan_runtime:{plan_id}")
  if raw is None:
    return None
  try:
    state = json.loads(_text(raw))
  except (TypeError, ValueError):
    return None
  return state if isinstance(state, dict) else None


async def reserve_group(client: Any, symbol: str, *, plan_id: str, direction: str, entry_expires_at: int, now: int) -> str | None:
  """Take the symbol's one swing slot atomically. Returns the plan id holding it when refused, else None."""
  record = json.dumps({"plan_id": plan_id, "direction": direction, "entry_expires_at": entry_expires_at}, sort_keys=True)
  key = group_key(symbol)
  for _ in range(2):
    if await client.set(key, record, nx=True, ex=_GROUP_TTL_SECONDS):
      return None
    raw = await client.get(key)
    if raw is None:
      continue
    try:
      held = json.loads(_text(raw))
      holder = str(held["plan_id"])
    except (TypeError, ValueError, KeyError):
      held, holder = {}, ""
    if holder == plan_id:
      return None
    if holder and group_is_active(held, await _runtime_state(client, holder), now=now):
      return holder
    await client.delete(key)
  return "unknown"


async def release_group(client: Any, symbol: str, *, plan_id: str) -> None:
  key = group_key(symbol)
  raw = await client.get(key)
  if raw is None:
    return
  try:
    if str(json.loads(_text(raw))["plan_id"]) == plan_id:
      await client.delete(key)
  except (TypeError, ValueError, KeyError):
    await client.delete(key)


async def remember_plan_id(client: Any, plan_id: str) -> None:
  """The intraday exposure checks drop every plan id in this set."""
  await client.sadd(SWING_PLAN_IDS_KEY, plan_id)
  await client.expire(SWING_PLAN_IDS_KEY, _GROUP_TTL_SECONDS * 3)


async def count(client: Any, symbol: str, name: str, reason: str | None = None, *, once: str | None = None) -> None:
  """``swing:metric:<name>`` counters; ``once`` dedupes a counter that a retried cycle would repeat."""
  from app.autotrade.lifecycle import increment_metric

  if once is not None and not await client.set(f"swing:metric_once:{symbol.upper()}:{name}:{once}", "1", nx=True, ex=_GROUP_TTL_SECONDS):
    return
  await increment_metric(client, f"swing:metric:{name}", symbol=symbol, dimensions=None if reason is None else {"reason": reason})


async def handle_swing_matches(client: Any, symbol: str, spot: Any, matches: list[Any], *, now: int) -> list[str]:
  """Evaluate the symbol's executable swing matches, oldest first. Returns the plan ids published this cycle. Never raises into the intraday cycle."""
  published: list[str] = []
  for match in sorted(matches, key=lambda m: (m.issued_at, m.match_id)):
    try:
      plan_id = await _publish_one(client, symbol, spot, match, now=now)
    except Exception:
      log.exception("swing lane failed symbol=%s setup_id=%s", symbol, match.match_id)
      continue
    if plan_id is not None:
      published.append(plan_id)
  return published


async def _publish_one(client: Any, symbol: str, spot: Any, match: Any, *, now: int) -> str | None:
  from app.autotrade import reaction_freshness, worker
  from app.autotrade.go_plan_cancel import read_plan_cancel
  from app.autotrade.risk_leg import load_account_equity
  from app.autotrade.trade_plan_builder import resolve_max_spread_ticks
  from app.autotrade.setup_lifecycle import (
    EXPIRED, INVALIDATED, PLAN_BUILT, PLAN_PUBLISHED, SetupLifecycleError, claim_active_thesis, is_publishable_setup_state, load_setup,
    release_active_thesis, transition_setup,
  )
  from app.autotrade.trade_plan_stream import publish_trade_plan
  from app.core import instrument_geometry
  from app.core.config import runtime_config

  setup_id = match.match_id
  plan_id = f"v8:{setup_id}"
  settings = swing_settings(runtime_config)

  async def end(state: str, reason: str, message: str) -> None:
    try:
      await transition_setup(client, setup_id, state, reason_code=reason)
    except SetupLifecycleError:
      log.exception("swing setup could not end symbol=%s setup_id=%s", symbol, setup_id)
    await worker.emit_lifecycle(
      client, state, symbol=symbol, match_id=setup_id, correlation_id=setup_id, timeframe=match.source_tf, reason_code=reason, message=message,
    )
    await release_active_thesis(client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id)
    await worker._consume_strategy_match(client, symbol, match)
    await count(client, symbol, "expired" if state == EXPIRED else "rejected", reason, once=setup_id)
    from app.autotrade import swing_cards

    await swing_cards.post_closed(client, match.swing, reason)

  async def wait(reason: str, message: str, measured: Mapping[str, Any] | None = None) -> None:
    await worker.record_route_outcome(
      client, match, stage="candidate_claim", status="waiting", reason_code=reason, message=message, measured=dict(measured or {}),
      retained=True, publish_status=False,
    )
    await count(client, symbol, "refused", reason, once=f"{setup_id}:{reason}")

  existing = await worker.resolve_existing_v8_state(client, match)
  if existing.already_terminal:
    return None
  if existing.already_published:
    if existing.setup_state == PLAN_BUILT:
      await transition_setup(client, setup_id, PLAN_PUBLISHED, reason_code="v8_publish_reconciled")
    return None
  # The switches of the intraday admission, without its confluence floor (a zone-reaction rubric the swing chain does not use).
  if not (runtime_config.auto_algo.enabled and runtime_config.auto_algo.strategy_match_enabled and settings.enabled):
    await end(INVALIDATED, "strategy_disabled", "HTF swing execution is disabled")
    return None
  withdrawn = await read_plan_cancel(client, plan_id)
  if withdrawn is not None:
    await worker._consume_strategy_match(client, symbol, match)
    return None
  record = await load_setup(client, setup_id)
  if record is None or not is_publishable_setup_state(record.state):
    return None
  if match.expires_at and now >= int(match.expires_at):
    await end(EXPIRED, "setup_expired", "swing setup expired before execution")
    return None
  inst = instrument_geometry.instrument_runtime(symbol)
  freshness = reaction_freshness.freshness_settings(inst)
  entry_expires_at = int(match.swing.get("valid_until") or match.expires_at) if isinstance(match.swing, Mapping) else int(match.expires_at)
  if reaction_freshness.applies(match, freshness):
    if reaction_freshness.is_stale(match, freshness, now):
      await end(EXPIRED, reaction_freshness.REACTION_STALE, "the M5 confirmation is too old to enter")
      return None
    entry_expires_at = min(entry_expires_at, reaction_freshness.deadline_ts(match, freshness))
  if spot is None or not spot.fresh:
    await wait("stale_spot", "fresh bid/ask snapshot is required")
    return None

  ratios = inst.technical_targeting_for_strategy(match.strategy)
  if ratios is None:
    await end(INVALIDATED, "swing_targeting_missing", f"{symbol} declares no technical targeting for {match.strategy}")
    return None
  units = instrument_geometry.instrument_runtime(symbol).units
  bid = float(getattr(spot, "bid", None) or spot.price)
  ask = float(getattr(spot, "ask", None) or spot.price)
  from app.autotrade import live_gate

  risk_decision = await live_gate.decide(client, symbol, live_gate.strategy_id_of(match), now=now)
  try:
    draft = build_swing_plan(
      match,
      bid=bid,
      ask=ask,
      account_equity=await load_account_equity(client, symbol),
      pip_size=float(units.pip_size),
      pip_value_per_lot=float(units.pip_value_per_lot),
      price_digits=int(units.price_digits),
      max_volume=int(instrument_geometry.plan_max_volume(symbol)),
      max_spread_ticks=resolve_max_spread_ticks(
        max_spread_pips=float(getattr(getattr(getattr(inst, "execution", None), "entry", None), "max_spread_pips", 5) or 5),
        pip_size=float(units.pip_size), price_digits=int(units.price_digits),
      ),
      ratio_table=ratios["close_ratios"],
      settings=settings,
      entry_expires_at=entry_expires_at,
      now=now,
      risk_scale=risk_decision.multiplier,
      risk_tags=risk_decision.tags() if risk_decision.tier != "off" or risk_decision.brake else (),
    )
  except SwingPlanRejected as exc:
    if exc.wait:
      await wait(exc.reason_code, exc.message, exc.measured)
    else:
      await end(EXPIRED if exc.reason_code == RAN_AWAY else INVALIDATED, exc.reason_code, exc.message)
    return None

  holder = await reserve_group(client, symbol, plan_id=plan_id, direction=match.direction, entry_expires_at=entry_expires_at, now=now)
  if holder is not None:
    await wait(SWING_GROUP_ACTIVE, f"one swing group per symbol: {holder} is still open or pending", {"holder_plan_id": holder})
    return None
  if not await claim_active_thesis(client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id):
    await release_group(client, symbol, plan_id=plan_id)
    await end(INVALIDATED, "thesis_already_owned", "the swing setup's thesis is already owned")
    return None
  on_stream = False
  try:
    live = await load_setup(client, setup_id)
    if live is None or not is_publishable_setup_state(live.state):
      raise SetupLifecycleError(f"setup {setup_id} is no longer publishable")
    if live.state != PLAN_BUILT:
      await transition_setup(client, setup_id, PLAN_BUILT, reason_code="v8_builder")
    await remember_plan_id(client, plan_id)
    await publish_trade_plan(client, draft.plan)
    on_stream = True
    await transition_setup(client, setup_id, PLAN_PUBLISHED, reason_code="v8_stream_publish")
  except Exception:
    log.exception("swing plan publish failed symbol=%s setup_id=%s", symbol, setup_id)
    if not on_stream:
      await release_group(client, symbol, plan_id=plan_id)
      await release_active_thesis(client, symbol=symbol, thesis_id=match.thesis_id, setup_id=setup_id)
      return None
  await count(client, symbol, "published", once=setup_id)
  await _after_publish(client, symbol, spot, match, draft, risk_decision, now=now)
  log.info(
    "swing plan published id=%s symbol=%s direction=%s entry=%s stop=%s stop_pips=%.0f lots=%s",
    plan_id, symbol, match.direction, draft.plan.entry.type, draft.plan.stop.price, draft.stop_pips, draft.lots,
  )
  return plan_id


def snapshot_admission(draft: SwingDraft, match: Any, narrative: str) -> dict[str, Any]:
  """The swing facts of ``auto_trade_plan_snapshots.admission``."""
  swing = match.swing or {}
  return {
    "lane": "swing",
    "d1_bias": swing.get("d1", {}).get("bias"),
    "h4_poi": {"low": swing.get("h4", {}).get("low"), "high": swing.get("h4", {}).get("high")},
    "m30_zone": {"low": swing.get("m30", {}).get("zone_low"), "high": swing.get("m30", {}).get("zone_high")},
    "m5_confirmation": swing.get("m5", {}).get("confirmation"),
    "m5_confirmation_time": swing.get("m5", {}).get("confirmation_time"),
    "invalidation": swing.get("invalidation"),
    "stop_pips": draft.stop_pips,
    "targets": [{"price": float(price), "r": r, "label": label, "source": source} for price, r, label, source in draft.targets_r],
    "risk_percent": float(draft.risk_percent),
    "lots": float(draft.lots),
    "risk_amount": draft.risk_amount,
    "narrative": narrative,
  }


async def _after_publish(client: Any, symbol: str, spot: Any, match: Any, draft: SwingDraft, risk_decision: Any, *, now: int) -> None:
  """Evidence and the trade card: neither may undo the published plan."""
  from app.autotrade import swing_cards
  from app.autotrade.go_opportunity_policy import opportunity_id_for_match_id
  from app.autotrade.plan_snapshot import build_plan_snapshot
  from app.core import instrument_geometry
  from app.persistence.store import record_plan_snapshot

  units = instrument_geometry.instrument_runtime(symbol).units
  narrative = swing_narrative.executed(match.swing or {}, int(units.price_digits), quality=match.quality_overall)
  try:
    snapshot = build_plan_snapshot(
      plan=draft.plan, match=match, opportunity_id=opportunity_id_for_match_id(match.match_id), admitted_at=now,
      gate_measured={"planned_execution_route": draft.plan.entry.type, "planned_final_stop_pips": draft.stop_pips},
      spot=spot, pip_size=float(units.pip_size),
    )
    snapshot["admission"] = {
      **snapshot_admission(draft, match, narrative),
      "risk_tier": risk_decision.tier, "risk_multiplier": float(risk_decision.multiplier), "day_brake": risk_decision.brake,
    }
    await record_plan_snapshot(snapshot)
  except Exception:
    log.exception("swing plan snapshot not persisted plan_id=%s", draft.plan.plan_id)
  try:
    await live_gate.count_plan(client, symbol, risk_decision)
  except Exception:
    log.exception("plan_risk_tier counter failed plan_id=%s", draft.plan.plan_id)
  await swing_cards.post_executing(client, match, draft, narrative)
