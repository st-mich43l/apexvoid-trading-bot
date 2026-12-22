"""Build TradePlan V8 from an already-confirmed StrategyMatch.

This is a pure translation, not a
second decision: `StrategyMatch` already carries Python's confirmed
strategy/direction/entry-zone/structural-invalidation-price/target-pip-ladder
(the scanner "owns the complete price-action decision", per
strategy_match.py's own docstring). This module reshapes that already-decided
data into the V8 contract shape by calling the SAME `evaluate_execution_policy`
function that owns route/stop planning
(app/autotrade/execution_policy.py) - it does not classify regime, resolve a
route from scratch, or compute a stop independently. `entry.type` is whatever
`evaluate_execution_policy` resolved
(market/market_watch/single_limit/limit_ladder/market_with_limit_scale),
`stop.price` is exactly the Python-planned protective stop, `analysis.bias`/
`analysis.regime`/`source_structure.kind` are the real values captured on the
StrategyMatch at detection time (see strategy_match.py's structural_kind/
structural_timeframe/htf_bias/regime_kind fields) - never derived from
direction.

Wired into worker.py's live publish path behind AUTO_TRADE_CONTRACT_MODE
(app/autotrade/worker.py::_publish_trade_plan_v8).
"""

from __future__ import annotations

import logging
import math
from dataclasses import replace
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Mapping, Sequence

from app.autotrade.execution_policy import (
  ENTRY_ZONE_BELOW_MINIMUM_WIDTH, _default_runtime_cfg, _instrument_context, evaluate_execution_policy,
)
from app.autotrade.execution_route import ENTRY_BEYOND_PROJECTED_LINE, PROJECTION_STALE
from app.analysis_client.provenance import GO_ORIGIN_TAG
from app.autotrade.card_prices import snap_measured_to_card_prices
from app.autotrade.live_gate import floor_lots, floor_percent_to_min_lot, min_lots_after_multipliers, scale_leg_lots, scale_multiplier
from app.autotrade.risk_leg import plan_risk_leg
from app.autotrade.risk_capped_entry import (
  RISK_CAP_EXCEEDED, RISK_LADDER_UNAVAILABLE, RISK_REJECTION_CODES, adverse_slippage_headroom_ticks, entry_risk_settings, first_leg_violation, max_stop_distance,
)
from app.autotrade.xau_ladder import LADDER_UNAVAILABLE, ladder_geometry_problem, ladder_settings
from app.autotrade.strategy_catalog import exposure_lane
from app.autotrade.strategy_match import StrategyMatch, is_single_price_match
from app.autotrade import reaction_freshness
from app.autotrade.protective_stop import scalp_stop_limits
from app.autotrade.strategy_taxonomy import is_m1_scalp_strategy, is_scalp_strategy
from app.autotrade.trade_plan import (
  ENTRY_TYPE_LIMIT_LADDER,
  ENTRY_TYPE_MARKET,
  ENTRY_TYPE_MARKET_WATCH,
  ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
  ENTRY_TYPE_SINGLE_LIMIT,
  ORDER_TYPE_LIMIT,
  ORDER_TYPE_MARKET,
  TradePlan,
  TradePlanAnalysis,
  TradePlanEntry,
  TradePlanEntryLeg,
  TradePlanExecutionPolicy,
  TradePlanManagement,
  TradePlanProvenance,
  TradePlanRisk,
  TradePlanSizing,
  TradePlanSourceStructure,
  TradePlanStop,
  TradePlanTarget,
)


PLANNING_REJECTIONS = frozenset({ENTRY_ZONE_BELOW_MINIMUM_WIDTH, LADDER_UNAVAILABLE, PROJECTION_STALE, ENTRY_BEYOND_PROJECTED_LINE}) | RISK_REJECTION_CODES


log = logging.getLogger(__name__)


class TradePlanBuildRejected(Exception):
  """Raised when the underlying execution-policy evaluation blocks a plan.

  Carries the reason_code/message of the failed check, so operators diagnosing
  "why didn't this become a plan" see one consistent vocabulary.
  """

  def __init__(self, reason_code: str, message: str, measured: dict[str, Any]):
    super().__init__(message)
    self.reason_code = reason_code
    self.message = message
    self.measured = measured


def _parse_bar_ts(event_ts: str, fallback: int) -> int:
  try:
    return int(event_ts)
  except (TypeError, ValueError):
    return fallback


def resolve_max_spread_ticks(
  *,
  max_spread_pips: float | int,
  pip_size: Decimal | float,
  price_digits: int,
) -> int:
  """Convert configured max spread in pips into broker tick count.

  Live incident 2026-08-05: plans shipped ``max_spread_ticks=8`` hardcoded
  while XAU digits=2 (tick 0.01) and live spread sat at ~0.09 (=9 ticks).
  market_watch saw quote overlapping the zone, then Wait'd on
  ``spread_exceeds_declared_limit`` for the whole window; after price left
  the zone the last wait reason flipped to ``outside_zone`` and Telegram
  lied that price "never returned". Deriving ticks from
  ``execution.entry.max_spread_pips`` (× pip / tick) keeps the plan gate
  aligned with the same pip budget AutoTradeOptions already uses.
  """
  pip = float(pip_size)
  digits = max(0, int(price_digits))
  tick = 10.0 ** (-digits)
  if pip <= 0 or tick <= 0:
    return 8
  ticks = math.ceil(float(max_spread_pips) * pip / tick)
  return max(1, int(ticks))


def _resolve_cfg(cfg: Any | None) -> Any:
  if cfg is not None:
    return cfg
  from app.core.config import runtime_config as _rc
  return _rc


def _tiered_risk_percent(tiers: Any, equity: float | None) -> float | None:
  """Risk percent for `equity` from a pack's `risk_percent_by_equity` points ([{equity, risk_percent}, ...]), linear between neighbouring points.

  None when the equity is unknown or below the first point (the caller then keeps the owner equity table); at or above the last point the last percent applies.
  """
  if equity is None or not tiers:
    return None
  points = sorted((float(t["equity"]), float(t["risk_percent"])) for t in tiers)
  if not points or equity < points[0][0]:
    return None
  if equity >= points[-1][0]:
    return points[-1][1]
  for (e0, r0), (e1, r1) in zip(points, points[1:]):
    if e0 <= equity <= e1:
      return r0 if e1 == e0 else r0 + (r1 - r0) * (equity - e0) / (e1 - e0)
  return None


def pack_risk_sizing(
  cfg: Any,
  *,
  account_equity: float | None,
  risk_leg: Any,
  stop_price: Decimal,
  pip_size: Any,
  pip_value_per_lot: float | None = None,
  risk_scale: Decimal = Decimal("1"),
  auto: bool = False,
) -> tuple[Decimal, Decimal] | None:
  """(main risk percent, total risk percent) when the instrument pack sizes by risk, else None (the owner equity table applies).

  ``auto`` (the Algo Bot's own plans, ``build_trade_plan_from_strategy_match``) reads the pack's ``sizing.auto_risk_percent`` when it declares one; manual plans never do and keep ``risk_percent``.

  The pack's `sizing: {mode: risk, risk_percent: N}` (FX 2%) or `risk_percent_by_equity` (XAU) gives the TOTAL loss at the stop. The separately-sized risk leg's own
  loss (its lots x the distance from its price to the stop x pip value) is taken out, so the main ladder carries the remainder; the executor sizes lots =
  equity x main percent / (stop pips x pip value per lot), floored to the broker step.
  """
  sizing = getattr(cfg, "sizing", None)
  if str(getattr(sizing, "mode", "") or "") != "risk":
    return None
  # A pack may declare its risk rule without applying it yet (``sizing.apply: false``): the instrument keeps the owner equity table. XAU does, until the
  # owner confirms the 6 Nov rule for it (FX1 keeps XAU byte-identical).
  if getattr(sizing, "apply", True) is False:
    return None
  tiers = getattr(sizing, "risk_percent_by_equity", None)
  total = _tiered_risk_percent(tiers, account_equity) if tiers else getattr(sizing, "risk_percent", None)
  auto_total = getattr(sizing, "auto_risk_percent", None) if auto and not tiers else None
  if auto_total is not None:
    total = auto_total
  if total is None or float(total) <= 0:
    return None
  total_percent = Decimal(str(total)) * risk_scale  # GATE1: the XAU risk leg's lots are scaled by the caller, so the remainder below scales with it
  main_percent = total_percent
  if risk_leg is not None and account_equity and account_equity > 0:
    # ``pip_value_per_lot`` is the live value for a JPY-quoted pair (app.autotrade.units); absent, the configured one.
    pip_value = pip_value_per_lot or getattr(getattr(cfg, "units", None), "pip_value_per_lot", None)
    if pip_value and float(pip_size) > 0:
      leg_loss = float(risk_leg.lots) * abs(float(risk_leg.price) - float(stop_price)) / float(pip_size) * float(pip_value)
      main_percent = max(Decimal("0.1"), total_percent - Decimal(str(round(100.0 * leg_loss / float(account_equity), 4))))
  return main_percent, total_percent


def _worst_leg_stop_pips(entry: Any, direction: str, stop_price: Decimal, pip_size: Any) -> float:
  prices = [float(price) for price in entry.entry_prices()]  # the ladder's legs, or the one order price
  if not prices or not float(pip_size):
    return 0.0
  worst = max(prices) if direction == "BUY" else min(prices)
  return abs(worst - float(stop_price)) / float(pip_size)


def _floored_percent(percent: Decimal, equity: float | None, stop_pips: float, pip_value: float | None) -> tuple[Decimal, bool]:
  return floor_percent_to_min_lot(percent, equity=equity, stop_pips=stop_pips, pip_value_per_lot=pip_value)


def _estimated_lots(
  *, entry: Any, symbol: str, direction: str, stop_price: Decimal, pip_size: Any, account_equity: float, cfg: Any, risk_sized: bool, main_risk_percent: Decimal,
  risk_multiplier: Decimal, risk_percent: Decimal, pip_value_per_lot: float | None,
) -> float | None:
  """Lots the executor will size the plan to, estimated from the worst entry leg (shared by both fitting rules)."""
  leg_pip_value = float(pip_value_per_lot or getattr(getattr(cfg, "units", None), "pip_value_per_lot", 0) or 0)
  leg_prices = [float(leg.price) for leg in entry.legs]
  worst_leg = max(leg_prices) if direction == "BUY" else min(leg_prices)
  leg_stop_pips = abs(worst_leg - float(stop_price)) / float(pip_size) if float(pip_size) else 0.0
  if leg_pip_value <= 0 or leg_stop_pips <= 0:
    return None
  if risk_sized:
    return math.floor(float(account_equity) * float(main_risk_percent) / 100.0 / (leg_stop_pips * leg_pip_value) * 100.0) / 100.0
  from app.autotrade.group_exposure import planned_lots

  return planned_lots(
    symbol=symbol, equity=float(account_equity), sizing_mode="equity_table", risk_multiplier=float(risk_multiplier), risk_percent=float(risk_percent),
    stop_pips=leg_stop_pips, pip_value_per_lot=leg_pip_value,
  )


def _fit_deep_legs(
  entry: Any, *, symbol: str, direction: str, stop_price: Decimal, pip_size: Any, account_equity: float | None, cfg: Any, risk_sized: bool,
  main_risk_percent: Decimal, risk_multiplier: Decimal, risk_percent: Decimal, pip_value_per_lot: float | None,
) -> Any:
  if len(entry.legs) < 2 or not account_equity or account_equity <= 0:
    return entry
  estimated = _estimated_lots(
    entry=entry, symbol=symbol, direction=direction, stop_price=stop_price, pip_size=pip_size, account_equity=account_equity, cfg=cfg, risk_sized=risk_sized,
    main_risk_percent=main_risk_percent, risk_multiplier=risk_multiplier, risk_percent=risk_percent, pip_value_per_lot=pip_value_per_lot,
  )
  if estimated is None or estimated <= 0:
    return entry
  fillable = max(1, int(round(estimated * 100.0 + 1e-6)))
  if fillable >= len(entry.legs):
    return entry
  kept = entry.legs[-fillable:]  # the deepest legs
  auto = ladder_settings(cfg).auto_ratio_table() or {}
  if fillable == 1:
    new_ratios = (Decimal("1"),)
  elif fillable in auto and len(auto[fillable]) == fillable:
    new_ratios = tuple(Decimal(str(r)) for r in auto[fillable])
  else:
    total_ratio = sum(leg.volume_ratio for leg in kept)
    new_ratios = tuple(leg.volume_ratio / total_ratio for leg in kept)
  kept = tuple(replace(leg, volume_ratio=ratio) for leg, ratio in zip(kept, new_ratios))
  kept = kept[:-1] + (replace(kept[-1], volume_ratio=Decimal("1") - sum(leg.volume_ratio for leg in kept[:-1])),)
  if entry.type == ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE:
    # L1 (the market leg) is gone: the rest rest as limits, and the contract requires a market L1 for market_with_limit_scale.
    kept = tuple(replace(leg, order_type=ORDER_TYPE_LIMIT) for leg in kept)
    return replace(entry, type=ENTRY_TYPE_LIMIT_LADDER, legs=kept, zone_low=None, zone_high=None, price_side=None)
  return replace(entry, legs=kept)


def fit_entry_legs_to_volume(
  entry: Any,
  *,
  symbol: str,
  direction: str,
  stop_price: Decimal,
  pip_size: Any,
  account_equity: float | None,
  cfg: Any,
  risk_sized: bool,
  main_risk_percent: Decimal,
  risk_multiplier: Decimal,
  risk_percent: Decimal,
  pip_value_per_lot: float | None = None,
  deep_legs_first: bool = False,
) -> Any:
  """Keep as many entry legs as the estimated volume can fill (0.01 lot each).

  A volume that cannot give every leg the broker minimum collapses to ONE full-volume entry in the executor (VolumePlanner.SplitEntryVolume). A 3-leg XAU ladder
  (60/20/20) becomes 60/40 at two legs; other counts renormalise their ratios. Nothing changes when the volume is unknown or fills every leg.

  ``deep_legs_first`` (X3, the Auto XAU ladder split 20/20/60): the DEEP legs are kept and the shallow ones dropped, because the 60% deep leg is what that split is for
  and the executor's collapse would otherwise put the whole volume on the shallow L1. Three legs that cannot all fill become L2 + L3 (the 2-leg Auto split, 40/60), then
  L3 alone; two legs become L2 alone. A market L1 that is dropped turns a ``market_with_limit_scale`` entry into a ``limit_ladder`` of resting limits (the contract needs a
  market L1 for the first type). Every other plan is unchanged.
  """
  if deep_legs_first:
    return _fit_deep_legs(
      entry, direction=direction, stop_price=stop_price, pip_size=pip_size, account_equity=account_equity, cfg=cfg, risk_sized=risk_sized,
      main_risk_percent=main_risk_percent, pip_value_per_lot=pip_value_per_lot, symbol=symbol, risk_multiplier=risk_multiplier, risk_percent=risk_percent,
    )
  if len(entry.legs) < 3 or not account_equity or account_equity <= 0:
    return entry
  leg_pip_value = float(pip_value_per_lot or getattr(getattr(cfg, "units", None), "pip_value_per_lot", 0) or 0)
  leg_prices = [float(leg.price) for leg in entry.legs]
  worst_leg = max(leg_prices) if direction == "BUY" else min(leg_prices)
  leg_stop_pips = abs(worst_leg - float(stop_price)) / float(pip_size) if float(pip_size) else 0.0
  if leg_pip_value <= 0 or leg_stop_pips <= 0:
    return entry
  if risk_sized:
    estimated_lots = math.floor(
      float(account_equity) * float(main_risk_percent) / 100.0 / (leg_stop_pips * leg_pip_value) * 100.0
    ) / 100.0
  else:
    from app.autotrade.group_exposure import planned_lots
    estimated_lots = planned_lots(
      symbol=symbol, equity=float(account_equity), sizing_mode="equity_table",
      risk_multiplier=float(risk_multiplier), risk_percent=float(risk_percent),
      stop_pips=leg_stop_pips, pip_value_per_lot=leg_pip_value,
    )
  if estimated_lots is None or estimated_lots <= 0:
    return entry
  fillable = max(1, int(round(estimated_lots * 100.0 + 1e-6)))
  if not 2 <= fillable < len(entry.legs):
    return entry
  kept = entry.legs[:fillable]
  if len(entry.legs) == 3 and fillable == 2:
    new_ratios = (Decimal("0.6"), Decimal("0.4"))
  else:
    total_ratio = sum(leg.volume_ratio for leg in kept)
    new_ratios = tuple(leg.volume_ratio / total_ratio for leg in kept)
  kept = tuple(replace(leg, volume_ratio=ratio) for leg, ratio in zip(kept, new_ratios))
  kept = kept[:-1] + (replace(kept[-1], volume_ratio=Decimal("1") - sum(leg.volume_ratio for leg in kept[:-1])),)
  return replace(entry, legs=kept)


def _declare_ladder_spacing(
  entry: Any, *, risk_leg: Any, match: Any, direction: str, pip_size: Any, cfg: Any, measured: dict[str, Any],
) -> tuple[Any, Any]:
  """ZL-1: a non-scalp XAU ladder is checked here once more, on the prices it will be submitted at, and declares its spacing to the executor.

  Distinct prices, each deeper than the one before, every gap at least the configured minimum: otherwise the plan is refused (``ladder_geometry_unavailable``);
  it is never repaired by moving a price. The risk leg is the planner's own trade-off leg: when it would sit within the minimum of an entry leg it is not
  declared (the plan keeps its ladder), so it can never become a second order at the same price. Scalps and every other instrument are untouched.
  """
  if (
    str(getattr(match, "symbol", "") or "").upper() not in {"XAU", "XAUUSD"}
    or len(entry.legs) < 2
    or is_scalp_strategy(
      str(getattr(match, "strategy", "") or ""),
      strategy_mode=str(getattr(match, "strategy_mode", "") or "") or None,
    )
    or str(getattr(match, "family", "") or "").casefold() == "scalp"
  ):
    return entry, risk_leg
  spacing = ladder_settings(cfg).min_spacing_price(pip_size)
  problem = ladder_geometry_problem(direction, [leg.price for leg in entry.legs], min_spacing=spacing)
  if problem is not None:
    raise TradePlanBuildRejected(
      LADDER_UNAVAILABLE,
      f"XAU ladder legs {[str(leg.price) for leg in entry.legs]} are not a valid ladder ({problem}; minimum spacing {spacing})",
      {**measured, "ladder_problem": problem, "min_leg_spacing": str(spacing)},
    )
  if risk_leg is not None and any(abs(risk_leg.price - leg.price) < spacing for leg in entry.legs):
    risk_leg = None
  return replace(entry, risk_leg=risk_leg, min_leg_spacing=spacing), risk_leg


def _equal_close_ratios(count: int) -> tuple[Decimal, ...]:
  if count == 0:
    return ()
  base = (Decimal("1") / count).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
  ratios = [base] * count
  # Ratios must sum to exactly 1.0 (TradePlan.validate enforces <= 1.0001);
  # any quantization remainder goes to the final (furthest, smallest-size)
  # target rather than being silently dropped.
  remainder = Decimal("1") - base * count
  ratios[-1] += remainder
  return tuple(ratios)


def _is_approved_policy_measured(measured: Mapping[str, Any]) -> bool:
  """True when measured already carries a final execution-policy decision."""
  if not measured:
    return False
  if measured.get("planned_stop_error"):
    return False
  has_stop = measured.get("planned_stop_price") is not None
  has_route = bool(measured.get("planned_execution_route"))
  has_entry = measured.get("planned_entry_price") is not None
  return bool(has_stop and (has_route or has_entry))


def _reaction_stop_max_pips(cfg: Any | None) -> float | None:
  try:
    value = _resolve_cfg(cfg).execution.reaction.stop_max_pips
    return float(value) if value else None
  except (AttributeError, TypeError, ValueError):
    return None


def _enforce_entry_risk(
  entry: TradePlanEntry,
  *,
  stop: TradePlanStop,
  match: StrategyMatch,
  direction: str,
  pip_size: Any,
  cap_pips: Any,
  settings: Any,
  measured: dict[str, Any],
) -> TradePlanEntry:
  """RC-1: refuse a plan whose executable prices, judged one by one against the plan's own stop, break the ceiling; otherwise stamp the ceiling on the entry.

  The structural invalidation is also re-checked: a stop between price and Go's invalidation would be a tightened stop, which RC-1 never allows (the ceiling is met by
  refining the entry, never by moving the stop).
  """
  invalidation = getattr(match, "go_invalidation_price", None)
  if invalidation is not None:
    structural = Decimal(str(invalidation))
    if (direction == "BUY" and stop.price > structural) or (direction == "SELL" and stop.price < structural):
      raise TradePlanBuildRejected(
        RISK_CAP_EXCEEDED, f"the plan's stop {stop.price} is inside the structural invalidation {structural}: a stop is never tightened to meet the ceiling",
        {**measured, "risk_cap_pips": float(cap_pips), "structural_invalidation": float(structural), "planned_stop_price": float(stop.price)},
      )
  prices = list(entry.entry_prices())
  if entry.risk_leg is not None:
    prices.append(entry.risk_leg.price)
  violation = first_leg_violation(direction=direction, stop=stop.price, prices=prices, pip_size=pip_size, cap_pips=cap_pips)
  if violation is not None:
    beyond_stop = violation.stop_pips <= 0
    raise TradePlanBuildRejected(
      RISK_LADDER_UNAVAILABLE if beyond_stop else RISK_CAP_EXCEEDED,
      f"final plan price {violation.price} is {violation.stop_pips:f} pips from the stop {stop.price} (ceiling {float(cap_pips):g}, entry price {violation.index + 1} of {len(prices)})",
      {
        **measured,
        "risk_cap_pips": float(cap_pips),
        "stop_reject_detail": "risk_capped_final_plan_leg_beyond_stop" if beyond_stop else "risk_capped_final_plan_over_ceiling",
        "offending_leg_price": float(violation.price),
        "offending_leg_stop_pips": float(violation.stop_pips),
        "planned_stop_price": float(stop.price),
      },
    )
  if not settings.enforce_before_submission:
    return entry
  return replace(entry, max_stop_distance=max_stop_distance(cap_pips, pip_size))


def scalp_slippage_ceiling_ticks(
  *,
  direction: str,
  stop_price: Decimal,
  leg_prices: Sequence[Any],
  pip_size: Decimal,
  price_digits: int,
  cap_pips: int,
) -> int:
  """Ticks of adverse fill the stop cap leaves above the planned legs of an M1 scalp.

  The cap is a distance from the worst planned leg to the absolute SL. A market leg that fills worse than planned (a late
  quote shift, a chase) lengthens that distance pip for pip, and the executor already refuses to send a market leg whose live
  quote is more than ``max_slippage_ticks`` past the leg's declared price (``slippage_exceeds_declared_limit``: it waits, it
  does not fill). Declaring only the headroom under the cap makes that existing check the pre-submission revalidation of the
  cap. ``0`` means the leg may fill at its price or better and no worse.
  """
  tick = Decimal(1).scaleb(-int(price_digits))
  if pip_size <= 0 or tick <= 0 or not leg_prices:
    return 0
  buy = str(direction).upper() == "BUY"
  widest = max(
    ((Decimal(str(price)) - stop_price) if buy else (stop_price - Decimal(str(price)))) / pip_size
    for price in leg_prices
  )
  headroom = (Decimal(cap_pips) - widest) * pip_size / tick
  return max(0, int(headroom.to_integral_value(rounding=ROUND_FLOOR)))



def _build_entry(
  *,
  route: str,
  direction: str,
  match: StrategyMatch,
  measured: dict[str, Any],
  expires_at: int,
  max_spread_ticks: int,
  max_slippage_ticks: int,
  slippage_ceiling_ticks: int | None = None,
) -> TradePlanEntry:
  if slippage_ceiling_ticks is not None:
    max_slippage_ticks = min(max_slippage_ticks, slippage_ceiling_ticks)
  if route == "market":
    # Scalping activation explicitly permits a trade-direction chase inside its
    # pip budget. Re-arming that already-confirmed decision as market_watch
    # against the abandoned structural zone made winning scalp plans wait
    # for a retrace and expire. The route planner marks only that case as a
    # full-market chase; ordinary in-zone market routes retain broker-side
    # zone revalidation through market_watch.
    if bool(measured.get("planned_market_immediate")):
      # Chase is intentional, but MaxSlippageTicks is now enforced on the
      # engine. Keep enough budget for a short continuation (~1.0 XAU /
      # ~100 ticks) without allowing multi-point blow-throughs past TP1.
      chase_slippage = max(max_slippage_ticks, 100)
      if slippage_ceiling_ticks is not None:
        chase_slippage = min(chase_slippage, slippage_ceiling_ticks)
      return TradePlanEntry(
        type=ENTRY_TYPE_MARKET,
        expires_at=expires_at,
        order_price=Decimal(str(measured["planned_entry_price"])),
        max_spread_ticks=max_spread_ticks,
        max_slippage_ticks=chase_slippage,
      )
    zone_low = Decimal(str(measured.get("planned_entry_zone_low", match.entry_low)))
    zone_high = Decimal(str(measured.get("planned_entry_zone_high", match.entry_high)))
    planned_entry = Decimal(str(measured["planned_entry_price"]))
    # A market watch is an execution-policy entry, not permission to fill at
    # any price in a broad technical zone. Cap only the adverse side at the
    # planned price while retaining better-price fills deeper in the zone.
    # Production 2026-10-02 a BUY planned 4184.04 inside
    # 4180.76-4187.76; publishing the full zone advertised/allowed ~87 pips
    # even though the policy intended a 50-pip entry.
    if direction == "BUY":
      zone_high = min(zone_high, planned_entry)
    else:
      zone_low = max(zone_low, planned_entry)
    if zone_low > zone_high:
      zone_low = zone_high = planned_entry
    return TradePlanEntry(
      type=ENTRY_TYPE_MARKET_WATCH,
      expires_at=expires_at,
      zone_low=zone_low,
      zone_high=zone_high,
      activation="quote_inside_zone",
      price_side="ask" if direction == "BUY" else "bid",
      max_spread_ticks=max_spread_ticks,
      max_slippage_ticks=max_slippage_ticks,
    )
  if route == "single_limit":
    single_price = measured.get("execution_model") == "single_price"
    return TradePlanEntry(
      type=ENTRY_TYPE_SINGLE_LIMIT,
      expires_at=expires_at,
      order_price=Decimal(str(measured["planned_entry_price"])),
      max_spread_ticks=max_spread_ticks,
      max_slippage_ticks=max_slippage_ticks,
      # TL-LIVE-2: the executor never submits a one-price limit once the quote has left the line by more than this (price units), however long the plan has been waiting.
      proximity=Decimal(str(measured["execution_proximity"])) if single_price and measured.get("execution_proximity") is not None else None,
    )
  if route == "market_with_limit_scale":
    leg_prices = measured.get("planned_leg_entry_prices") or []
    if len(leg_prices) < 2:
      raise TradePlanBuildRejected(
        "empty_reaction_scale_legs",
        "market_with_limit_scale route resolved with fewer than two leg prices",
        measured,
      )
    custom_ratios = measured.get("planned_leg_volume_ratios") or []
    if custom_ratios and len(custom_ratios) == len(leg_prices):
      ratios = [Decimal(str(value)) for value in custom_ratios]
      ratios[-1] += Decimal("1") - sum(ratios)
    else:
      ratios = [Decimal("0.80"), Decimal("0.20")]
      if len(leg_prices) != 2:
        ratio = (Decimal("1") / len(leg_prices)).quantize(
          Decimal("0.0001"), rounding=ROUND_HALF_UP,
        )
        ratios = [ratio] * len(leg_prices)
        ratios[-1] += Decimal("1") - ratio * len(leg_prices)
    legs = tuple(
      TradePlanEntryLeg(
        leg_id=f"L{index + 1}",
        price=Decimal(str(price)),
        volume_ratio=leg_ratio,
        order_type=ORDER_TYPE_MARKET if index == 0 else ORDER_TYPE_LIMIT,
      )
      for index, (price, leg_ratio) in enumerate(zip(leg_prices, ratios))
    )
    return TradePlanEntry(
      type=ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
      expires_at=expires_at,
      zone_low=Decimal(str(measured.get("planned_entry_zone_low", match.entry_low))),
      zone_high=Decimal(str(measured.get("planned_entry_zone_high", match.entry_high))),
      legs=legs,
      price_side="ask" if direction == "BUY" else "bid",
      max_spread_ticks=max_spread_ticks,
      max_slippage_ticks=max_slippage_ticks,
    )
  if route == "zone_split":
    leg_prices = measured.get("planned_leg_entry_prices") or []
    if not leg_prices:
      raise TradePlanBuildRejected(
        "empty_ladder_legs",
        "zone_split route resolved with no leg prices",
        measured,
      )
    custom_ratios = measured.get("planned_leg_volume_ratios") or []
    if custom_ratios and len(custom_ratios) == len(leg_prices):
      # DCA-into-zone scale ladder (owner spec): execution_route.py already
      # computed the exact first-leg/remainder split - use it verbatim
      # rather than the equal-split default below.
      ratios = [Decimal(str(value)) for value in custom_ratios]
      ratios[-1] += Decimal("1") - sum(ratios)
    else:
      ratio = (Decimal("1") / len(leg_prices)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP,
      )
      ratios = [ratio] * len(leg_prices)
      ratios[-1] += Decimal("1") - ratio * len(leg_prices)
    legs = tuple(
      TradePlanEntryLeg(
        leg_id=f"L{index + 1}",
        price=Decimal(str(price)),
        volume_ratio=leg_ratio,
      )
      for index, (price, leg_ratio) in enumerate(zip(leg_prices, ratios))
    )
    return TradePlanEntry(
      type=ENTRY_TYPE_LIMIT_LADDER,
      expires_at=expires_at,
      legs=legs,
      max_spread_ticks=max_spread_ticks,
      max_slippage_ticks=max_slippage_ticks,
    )
  raise TradePlanBuildRejected(
    "unresolved_execution_route",
    f"execution policy resolved an unsupported route: {route!r}",
    measured,
  )


# Stamped by the removed go_origin_risk_leg_enabled flag on Go matches adapted
# before PR #669 moved the RISK leg into execution policy. Nothing produces it
# now, but such a match keeps its tags in Redis and a plan built from it later
# would carry the opt-out and silently lose the risk leg.
_LEGACY_GO_RISK_LEG_OPT_OUT = "risk_leg:disabled"


def _plan_tags(match: StrategyMatch) -> tuple[str, ...]:
  tags = tuple(match.tags or ())
  if GO_ORIGIN_TAG not in tags:
    return tags
  return tuple(tag for tag in tags if tag != _LEGACY_GO_RISK_LEG_OPT_OUT)


def build_trade_plan_from_strategy_match(
  match: StrategyMatch,
  *,
  plan_id: str,
  setup_id: str,
  thesis_id: str,
  pip_size: Decimal,
  spot_price: float,
  regime: str | None,
  cfg: Any | None = None,
  opposing_zone_low: float | None = None,
  opposing_zone_high: float | None = None,
  opposing_zone_id: str | None = None,
  executable_quote: float | None = None,
  max_volume: int,
  max_spread_ticks: int | None = None,
  max_slippage_ticks: int = 10,
  be_after_target_index: int | None = 0,
  be_buffer_ticks: int = 6,
  max_group_risk_percent: Decimal = Decimal("2.0"),
  close_ratios: Sequence[Decimal] | None = None,
  analysis_engine_version: str = "",
  market_map_id: str = "",
  config_fingerprint: str = "",
  confirmation_source: str = "",
  execution_confirmation_bar_ts: int | None = None,
  zone_episode_id: str | None = None,
  trigger_wick_extreme: float | None = None,
  now_ts: int | None = None,
  publication_ts: int | None = None,
  approved_measured: Mapping[str, Any] | None = None,
  same_direction_stack: bool = False,
  same_direction_size_fraction: float = 0.60,
  account_equity: float | None = None,
  pip_value_per_lot: float | None = None,
  risk_scale: Decimal = Decimal("1"),
  risk_tags: Sequence[str] = (),
  sizing_record: dict[str, Any] | None = None,
) -> TradePlan:
  """Translate a CONFIRMED StrategyMatch into a TradePlan V8.

  ``risk_scale`` (GATE1, ``app.autotrade.live_gate``) multiplies the plan's SIZE only: ``risk_percent`` of a risk-sized plan, ``risk_multiplier`` of an owner-equity-table
  plan, the XAU risk leg's lots. It never touches the stop, entry, targets or ladder. A size that would fall below the broker minimum lot is raised to exactly the minimum.
  LOT1: where the instrument declares a lot floor (``live_gate.min_lots_after_multipliers``), the ladder stays at or above it, never above the full size; the sizes are
  written into ``sizing_record`` when the caller passes one.

  Raises TradePlanBuildRejected only for hard contract failures (missing
  thesis identity, empty targets, unresolved route, or unavailable stop).
  Preference / quality signals are recorded on the measured payload and
  never deny publication.

  When ``approved_measured`` already carries planned stop + route/entry,
  this function translates that decision and does not re-run geometry
  planning.

  ``now_ts`` re-anchors the published plan's entry/plan expiry to actual
  publication time. Live incident: match.expires_at is set once, when the
  underlying StrategyMatch was first built - a setup that then sat in
  WAITING_RETEST/IN_ZONE_WAITING_M1 for several minutes before its retest
  and M1 confirmation finally completed could still be under
  match.expires_at at publish time (the earlier expiry pre-check in
  _publish_trade_plan_v8 passes), but with almost none of its original TTL
  actually left - the plan reached the C# executor seconds before that
  stale deadline and expired without ever getting a chance to submit,
  despite the executable quote already being inside the zone at
  publication. The published plan's own window must start fresh from when
  it was actually published, not inherit whatever was left of the
  original match's clock.
  """
  if not match.targets_pips:
    raise TradePlanBuildRejected(
      "empty_target_config",
      f"StrategyMatch {match.match_id!r} has no targets_pips",
      {},
    )
  if not match.structural_zone_id:
    # Fail closed rather than fall back to match_id: match_id (and the
    # structural_thesis_id it's derived from) is re-hashed on every new
    # confirmation timestamp, so using it as a thesis_id would silently
    # let repeated confirmations of the same structure each look like a
    # brand new thesis - exactly what claim_active_thesis exists to
    # prevent. See app.autotrade.strategy_identity.thesis_id.
    raise TradePlanBuildRejected(
      "missing_stable_thesis_id",
      f"StrategyMatch {match.match_id!r} has no structural_zone_id to "
      "build a stable thesis identity from",
      {},
    )
  if not match.structural_kind:
    raise TradePlanBuildRejected(
      "missing_structural_kind",
      f"StrategyMatch {match.match_id!r} has no structural_kind",
      {},
    )
  if not match.htf_bias:
    raise TradePlanBuildRejected(
      "missing_htf_bias",
      f"StrategyMatch {match.match_id!r} has no htf_bias captured at "
      "detection time",
      {},
    )

  direction = match.direction
  pip = float(pip_size)

  if approved_measured is not None and _is_approved_policy_measured(approved_measured):
    measured = dict(approved_measured)
  else:
    evaluation = evaluate_execution_policy(
      match,
      spot_price=spot_price,
      regime=regime,
      pip_size=pip,
      cfg=cfg,
      opposing_zone_low=opposing_zone_low,
      opposing_zone_high=opposing_zone_high,
      opposing_zone_id=opposing_zone_id,
      executable_quote=executable_quote,
      trigger_wick_extreme=trigger_wick_extreme,
      now=now_ts,
    )
    # Builder plans geometry/stop/route only. Preference misses are telemetry
    # on the measured payload and never deny publication. Hard contract
    # failures (missing route/stop) still reject below.
    measured = dict(evaluation.measured)
    if not evaluation.allowed and evaluation.reason_code in PLANNING_REJECTIONS:
      # ZL-1: a zone too thin to be an entry zone, or one that cannot hold a price ladder, is refused under its own code (the worker rejects it at the gate before
      # this point; a direct caller must see the same reason, not a missing stop).
      raise TradePlanBuildRejected(evaluation.reason_code, evaluation.message, measured)
  if same_direction_stack:
    from app.autotrade.active_exposure import apply_same_direction_stack_sizing

    measured = apply_same_direction_stack_sizing(
      measured,
      size_fraction=same_direction_size_fraction,
    )
  if measured.get("planned_stop_error"):
    stop_error = str(measured["planned_stop_error"])
    known_stop_errors = {
      "stop_exceeds_envelope_after_wick",
      "stop_exceeds_max_envelope",
      "stop_exceeds_envelope_furthest_leg",
      "stop_exceeds_go_invalidation_envelope",
      "scalp_stop_exceeds_hard_cap",
      *RISK_REJECTION_CODES,
      "go_invalidation_not_beyond_buy_entries",
      "go_invalidation_not_beyond_sell_entries",
      "stop_inside_opposing_zone",
      "stop_inside_entry_zone",
      "stop_not_beyond_planned_entries",
    }
    raise TradePlanBuildRejected(
      stop_error if stop_error in known_stop_errors else "protective_stop_unavailable",
      stop_error,
      measured,
    )
  if "planned_stop_price" not in measured:
    raise TradePlanBuildRejected(
      "protective_stop_unavailable",
      "execution geometry produced no protective stop",
      measured,
    )
  if not measured.get("planned_execution_route"):
    raise TradePlanBuildRejected(
      "execution_route_unresolved",
      "execution route could not be resolved",
      measured,
    )

  # RC-1: the execution risk ceiling of a standard XAU plan. Derived here from the configuration and the match (not trusted from an approved measurement, which may predate
  # the configuration or the quote it was measured on): the final plan is judged against it below whatever produced the geometry.
  entry_risk = entry_risk_settings(_instrument_context(str(match.symbol), cfg if cfg is not None else _default_runtime_cfg()))
  # PR-Q2: an LTF CHoCH entry carries its own stop distance (confirmed_stop_pips): one order, no RC-1 refit, no card-price snapping, no risk leg.
  ltf_entry = match.confirmed_stop_pips is not None
  risk_capped_plan = (
    not ltf_entry
    and entry_risk.enforced
    and str(match.symbol).upper() in {"XAU", "XAUUSD"}
    and GO_ORIGIN_TAG in tuple(match.tags or ())
    and not is_scalp_strategy(str(match.strategy or ""), strategy_mode=str(match.strategy_mode or "") or None)
    and not is_m1_scalp_strategy(str(match.strategy or ""))
  )
  risk_cap_pips = entry_risk.fixed_stop_pips if risk_capped_plan else None

  # The card price is the order price: on gold the planner decides the final numbers
  # the card prints, and the executor places exactly them (see card_prices). A risk-capped
  # plan is NOT snapped: rounding the entry toward the stop or the stop away from it would
  # move the ceiling (or tighten the structural stop to recover it); the card prints its exact prices.
  if not risk_capped_plan and not ltf_entry:
    measured = snap_measured_to_card_prices(
      measured,
      direction=direction,
      symbol=match.symbol,
      strategy=match.strategy,
      pip_size=pip,
      targets_pips=tuple(int(value) for value in match.targets_pips or ()),
      reaction_stop_max_pips=_reaction_stop_max_pips(cfg),
    )

  policy_target_prices = tuple(
    Decimal(str(price))
    for price in (measured.get("planned_target_prices") or ())
  )
  policy_close_ratios = tuple(
    Decimal(str(ratio))
    for ratio in (measured.get("planned_target_close_ratios") or ())
  )
  target_policy_mode = str(measured.get("target_policy_mode") or "")
  fixed_rr = target_policy_mode == "fixed_rr"
  policy_targets = target_policy_mode in {"fixed_rr", "scalp_rr"}
  if policy_targets:
    if (
      not policy_target_prices
      or len(policy_target_prices) != len(policy_close_ratios)
      or any(ratio <= 0 for ratio in policy_close_ratios)
      or sum(policy_close_ratios) != Decimal("1")
    ):
      raise TradePlanBuildRejected(
        "invalid_fixed_rr_target" if fixed_rr else "invalid_scalp_rr_target",
        f"{target_policy_mode} policy must produce aligned targets whose ratios sum to 1",
        measured,
      )
    ratios = policy_close_ratios
    target_values = policy_target_prices
  else:
    ratios = (
      tuple(Decimal(str(r)) for r in close_ratios)
      if close_ratios is not None
      else _equal_close_ratios(len(match.targets_pips))
    )
    entry_reference = Decimal(str(measured["planned_entry_price"]))
    sign = Decimal("1") if direction == "BUY" else Decimal("-1")
    target_values = tuple(
      entry_reference + sign * (Decimal(pips) * pip_size)
      for pips in match.targets_pips
    )
    snapped_targets = measured.get("card_price_snap_target_prices")
    if snapped_targets and len(snapped_targets) == len(target_values):
      target_values = tuple(Decimal(str(price)) for price in snapped_targets)
  if len(ratios) != len(target_values):
    raise TradePlanBuildRejected(
      "target_ratio_mismatch",
      f"close_ratios length {len(ratios)} does not match targets "
      f"length {len(target_values)}",
      measured,
    )

  targets = tuple(
    TradePlanTarget(
      target_id=f"TP{index + 1}",
      type="absolute",
      price=price,
      close_ratio=ratio,
    )
    for index, (price, ratio) in enumerate(zip(target_values, ratios))
  )

  ttl_seconds = max(60, int(match.expires_at) - int(match.issued_at))
  published_expires_at = (
    int(match.expires_at) if now_ts is None else int(now_ts) + ttl_seconds
  )
  if is_single_price_match(match):
    # TL-LIVE-2: a projected price is valid until the instant Go published and not a second longer. Re-anchoring the window to publication time (above) would keep a
    # stale line's order alive, so a one-price plan expires exactly at valid_until and the executor withdraws an unfilled order then.
    published_expires_at = int(match.execution_valid_until)

  # F1: a confirmed reaction may be entered until its freshness deadline. Only the ENTRY window is capped (the executor withdraws unfilled legs at entry.expires_at and
  # keeps managing filled ones); the plan's own expiry, which also sets how long it is stored, stays.
  entry_expires_at = published_expires_at
  freshness = reaction_freshness.freshness_settings(_instrument_context(str(match.symbol), cfg if cfg is not None else _default_runtime_cfg()))
  if reaction_freshness.applies(match, freshness):
    deadline = reaction_freshness.deadline_ts(match, freshness)
    clock = publication_ts if publication_ts is not None else now_ts
    if clock is not None and int(clock) >= deadline:
      age_minutes = reaction_freshness.age_seconds(match, int(clock)) // 60
      raise TradePlanBuildRejected(
        reaction_freshness.REACTION_STALE,
        f"expired: reaction stale ({age_minutes} min); the entry window ended {freshness.max_minutes} min after the confirmation bar closed",
        {"confirmation_age_seconds_at_publish": reaction_freshness.age_seconds(match, int(clock)), "reaction_freshness_max_minutes": freshness.max_minutes},
      )
    entry_expires_at = min(published_expires_at, deadline)

  formation_bar_ts = _parse_bar_ts(
    str(match.touch_bar_ts or match.event_ts), match.issued_at,
  )
  confirmation_bar_ts = _parse_bar_ts(
    str(match.confirmation_bar_ts or match.event_ts), match.issued_at,
  )

  analysis = TradePlanAnalysis(
    strategy=match.strategy,
    strategy_family=match.family or match.strategy_mode,
    direction=direction,
    context_timeframes=(match.source_tf,),
    formation_timeframe=match.structural_timeframe or match.source_tf,
    confirmation_timeframe=match.source_tf,
    formation_bar_ts=formation_bar_ts,
    confirmation_bar_ts=confirmation_bar_ts,
    score=float(match.confluence),
    confluence=match.confluence,
    bias=match.htf_bias,
    regime=match.regime_kind or regime or "unknown",
    reasons=match.reasons,
    tags=_plan_tags(match) + tuple(risk_tags),
    confluence_v1=match.confluence_v1,
    confluence_v2=match.confluence_v2,
    confluence_v2_raw=match.confluence_v2_raw,
    confluence_scoring_version=match.confluence_scoring_version,
    math_fib_ratio=match.math_fib_ratio,
    math_velocity=match.math_velocity,
    math_acceleration=match.math_acceleration,
    math_pd=match.math_pd,
    math_feature_version=match.math_feature_version,
    mad_version=match.mad_version,
    mad_phase=match.mad_phase,
    mad_confidence=match.mad_confidence,
    mad_affinity=match.mad_affinity,
    mad_direction=match.mad_direction,
    mad_sweep_side=match.mad_sweep_side,
    mad_reclaim=match.mad_reclaim,
    mad_range_quality_atr=match.mad_range_quality_atr,
    mad_break_distance_atr=match.mad_break_distance_atr,
    mad_displacement_atr=match.mad_displacement_atr,
    mad_acceptance_closes=match.mad_acceptance_closes,
    mad_sweep_penetration_atr=match.mad_sweep_penetration_atr,
    mad_reclaim_depth_atr=match.mad_reclaim_depth_atr,
    mad_reason_code=match.mad_reason_code,
    mad_timeframe=match.mad_timeframe,
    mad_active=match.mad_active,
    mad_alignment=match.mad_alignment,
    mad_alignment_reasons=match.mad_alignment_reasons,
    mad_range_id=match.mad_range_id,
    mad_sequence_id=match.mad_sequence_id,
    mad_sequence_status=match.mad_sequence_status,
    structure_swing_class=match.structure_swing_class,
    structure_zone_strength=match.structure_zone_strength,
    entry_plan_kind=match.entry_plan_kind,
    entry_plan_price=match.entry_plan_price,
    entry_plan_room_r=match.entry_plan_room_r,
    entry_plan_effective_risk=match.entry_plan_effective_risk,
    candle_version=match.candle_version,
    candle_primary_pattern=match.candle_primary_pattern,
    candle_patterns=match.candle_patterns,
    candle_final_score=match.candle_final_score,
    candle_base_score=match.candle_base_score,
    candle_synergy_bonus=match.candle_synergy_bonus,
    candle_rejection_score=match.candle_rejection_score,
    candle_displacement_score=match.candle_displacement_score,
    candle_sequence_score=match.candle_sequence_score,
    candle_body_fraction=match.candle_body_fraction,
    candle_upper_wick_fraction=match.candle_upper_wick_fraction,
    candle_lower_wick_fraction=match.candle_lower_wick_fraction,
    candle_close_location=match.candle_close_location,
    candle_body_atr=match.candle_body_atr,
    candle_range_atr=match.candle_range_atr,
    candle_sweep=match.candle_sweep,
    candle_sweep_penetration_atr=match.candle_sweep_penetration_atr,
    candle_reclaim=match.candle_reclaim,
    candle_reclaim_depth_atr=match.candle_reclaim_depth_atr,
    candle_engulfing=match.candle_engulfing,
    candle_doji=match.candle_doji,
    candle_compression_score=match.candle_compression_score,
    candle_sequence_name=match.candle_sequence_name,
    candle_sequence_bars=match.candle_sequence_bars,
    key_level_opposing_zone_low=match.key_level_opposing_zone_low,
    key_level_opposing_zone_high=match.key_level_opposing_zone_high,
    key_level_opposing_zone_side=match.key_level_opposing_zone_side,
    opposing_zone_present=match.opposing_zone_present,
    opposing_zone_side=match.opposing_zone_side,
    opposing_zone_low=match.opposing_zone_low,
    opposing_zone_high=match.opposing_zone_high,
    opposing_zone_tier=match.opposing_zone_tier,
    opposing_zone_score=match.opposing_zone_score,
    opposing_zone_strength=match.opposing_zone_strength,
    opposing_raw_room_price=match.opposing_raw_room_price,
    opposing_room_pips=match.opposing_room_pips,
    opposing_room_atr=match.opposing_room_atr,
    opposing_room_r=match.opposing_room_r,
    opposing_before_tp1=match.opposing_before_tp1,
    opposing_displaced=match.opposing_displaced,
    opposing_mitigated=match.opposing_mitigated,
    opposing_room_pressure=match.opposing_room_pressure,
    opposing_risk_score=match.opposing_risk_score,
    opposing_action=match.opposing_action,
    opposing_reason_code=match.opposing_reason_code,
    trendline_v2=match.trendline_v2,
  )

  source_structure = TradePlanSourceStructure(
    structure_id=match.structural_zone_id,
    kind=match.structural_kind,
    timeframe=match.structural_timeframe or match.source_tf,
    low=Decimal(str(match.structural_zone_low or match.entry_low)),
    high=Decimal(str(match.structural_zone_high or match.entry_high)),
    invalidation_price=Decimal(str(match.structure_swing)),
  )

  cfg_resolved = _resolve_cfg(cfg)
  if max_spread_ticks is None:
    max_spread_pips = float(
      getattr(
        getattr(getattr(cfg_resolved, "execution", None), "entry", None),
        "max_spread_pips",
        5,
      )
      or 5
    )
    units_digits = getattr(getattr(cfg_resolved, "units", None), "price_digits", None)
    if units_digits is None:
      units_digits = getattr(
        getattr(getattr(cfg_resolved, "contract", None), "instrument", None),
        "price_digits",
        2,
      )
    price_digits = int(units_digits or 2)
    resolved_max_spread_ticks = resolve_max_spread_ticks(
      max_spread_pips=max_spread_pips,
      pip_size=pip_size,
      price_digits=price_digits,
    )
  else:
    resolved_max_spread_ticks = int(max_spread_ticks)

  slippage_ceiling_ticks: int | None = None
  if ltf_entry:
    slippage_ceiling_ticks = max_slippage_ticks  # one order at the CHoCH, not a scalp's chase budget
  elif risk_capped_plan and entry_risk.enforce_before_submission:
    # RC-1: the fill budget of a risk-capped market leg is what the ceiling leaves above the planned legs; a leg planned AT the ceiling gets 0 ticks (no adverse movement).
    risk_leg_prices = measured.get("planned_leg_entry_prices") or [measured["planned_entry_price"]]
    slippage_ceiling_ticks = adverse_slippage_headroom_ticks(
      direction=direction,
      stop=measured["planned_stop_price"],
      prices=risk_leg_prices,
      pip_size=pip_size,
      digits=int(
        getattr(getattr(cfg_resolved, "units", None), "price_digits", None)
        or getattr(getattr(getattr(cfg_resolved, "contract", None), "instrument", None), "price_digits", None)
        or 2
      ),
      cap_pips=risk_cap_pips,
    )
  elif is_m1_scalp_strategy(str(getattr(match, "strategy", "") or "")):
    # An M1 scalp's stop cap is a hard limit on the order actually sent: the fill budget is what the cap leaves above the
    # planned legs, not the generic 10 ticks (100 for a chase), which could add up to 10 pips to a 40-pip stop.
    scalp_leg_prices = measured.get("planned_leg_entry_prices") or [measured["planned_entry_price"]]
    slippage_ceiling_ticks = scalp_slippage_ceiling_ticks(
      direction=direction,
      stop_price=Decimal(str(measured["planned_stop_price"])),
      leg_prices=scalp_leg_prices,
      pip_size=Decimal(str(pip_size)),
      price_digits=int(
        getattr(getattr(cfg_resolved, "units", None), "price_digits", None)
        or getattr(getattr(getattr(cfg_resolved, "contract", None), "instrument", None), "price_digits", None)
        or 2
      ),
      cap_pips=scalp_stop_limits(cfg_resolved)[1],
    )

  entry = _build_entry(
    route=str(measured["planned_execution_route"]),
    direction=direction,
    match=match,
    measured=measured,
    expires_at=entry_expires_at,
    max_spread_ticks=resolved_max_spread_ticks,
    max_slippage_ticks=max_slippage_ticks,
    slippage_ceiling_ticks=slippage_ceiling_ticks,
  )

  stop = TradePlanStop(
    type="absolute",
    price=Decimal(str(measured["planned_stop_price"])),
    source=(
      "m1_trigger_wick"
      if trigger_wick_extreme is not None
      else "m5_structure"
      if confirmation_source == "m5_authoritative"
      else str(measured.get("stop_source", "protective_stop_plan"))
    ),
    structure_id=match.structural_zone_id,
    reason=(
      f"execution confirmation={confirmation_source or 'legacy_m1'}; "
      "app.autotrade.execution_policy.evaluate_execution_policy -> "
      "app.autotrade.protective_stop.plan_protective_stop"
    ),
  )

  # The planner owns the optional XAU risk leg: it is part of the plan and of
  # the card, and the executor places exactly the legs the plan declares.
  # The risk leg is a swing-sized trade-off leg 15 pips inside a 50-70 pip gold
  # stop. A scalp's stop is 30-40 pips (auto_algo.strategies.scalping.stop), so the
  # same leg would still add size to a trade whose point is a fixed, small risk.
  risk_leg = None if ltf_entry or (risk_capped_plan and entry_risk.ladder != "three_leg") or is_scalp_strategy(
    str(getattr(match, "strategy", "") or ""),
    strategy_mode=str(getattr(match, "strategy_mode", "") or "") or None,
  ) else plan_risk_leg(
    symbol=match.symbol,
    direction=direction,
    entry=entry,
    stop_price=stop.price,
    pip_size=pip_size,
    digits=int(
      getattr(getattr(cfg_resolved, "units", None), "price_digits", None) or 2
    ),
    account_equity=account_equity,
    cfg=cfg_resolved,
    # SL60: the risk leg of a fixed-stop plan rests where entry_risk says (15 pips from the stop), the one place that distance is configured for it.
    pips_from_stop=entry_risk.risk_leg_offset_pips if risk_capped_plan else None,
  )
  full_risk_leg_lots = risk_leg.lots if risk_leg is not None else None
  if risk_leg is not None and risk_scale != 1:
    risk_leg = replace(risk_leg, lots=scale_leg_lots(risk_leg.lots, risk_scale))
  if risk_leg is not None:
    entry = replace(entry, risk_leg=risk_leg)
  entry, risk_leg = _declare_ladder_spacing(
    entry, risk_leg=risk_leg, match=match, direction=direction, pip_size=pip_size, cfg=cfg_resolved, measured=measured,
  )

  closes_at_first_target = (
    len(targets) == 1
    and targets[0].close_ratio == Decimal("1")
  )
  # fixed_rr prefers measured breakeven_after_r (cleared on 1R fallback).
  # Non-fixed_rr keeps the caller-supplied be_after_target_index.
  if fixed_rr:
    raw_be_r = measured.get("breakeven_after_r")
    if (
      raw_be_r is None
      or not targets
      or closes_at_first_target
    ):
      be_after_target_id = None
    else:
      be_r = float(raw_be_r)
      planned_multiples = [
        float(value)
        for value in (measured.get("planned_target_r_multiples") or ())
      ]
      be_index = next(
        (
          index
          for index, value in enumerate(planned_multiples)
          if abs(value - be_r) <= 1e-9
        ),
        None,
      )
      be_after_target_id = (
        targets[be_index].target_id
        if be_index is not None and be_index < len(targets)
        else None
      )
  elif be_after_target_index is None or not targets or closes_at_first_target:
    be_after_target_id = None
  else:
    be_after_target_id = targets[be_after_target_index].target_id
  trail_after_target_id = (
    str(measured["planned_trail_after_target_id"])
    if fixed_rr and measured.get("planned_trail_after_target_id")
    else None
  )
  trail_to_target_id = (
    str(measured["planned_trail_to_target_id"])
    if fixed_rr and measured.get("planned_trail_to_target_id")
    else None
  )
  management = TradePlanManagement(
    be_after_target_id=be_after_target_id,
    be_buffer_ticks=be_buffer_ticks,
    never_worsen_stop=True,
    trail_after_target_id=trail_after_target_id,
    trail_to_target_id=trail_to_target_id,
  )

  # Decided by the strategy itself (the taxonomy), like every other scalp gate. The
  # legacy family label and the "scalp_m1" mode string alone missed all five Go
  # scalps: they carry family "range_reversion" and a "go_m5_*" mode, so a
  # configured scalp sizing mode and the scalp risk percent never reached them.
  is_scalp_plan = (
    is_scalp_strategy(
      str(getattr(match, "strategy", "") or ""),
      strategy_mode=str(match.strategy_mode or "") or None,
    )
    or str(match.family or "").casefold() == "scalp"
  )
  scalp_risk = getattr(
    getattr(getattr(cfg_resolved, "strategies", None), "scalping", None),
    "risk",
    None,
  )
  scalp_risk_percent = Decimal(str(
    getattr(scalp_risk, "risk_percent_per_trade", 0.5) or 0.5
  ))
  scalp_sizing_mode = str(getattr(scalp_risk, "sizing_mode", "risk") or "risk")
  # Owner decision 2026-11-06: an instrument pack can size by risk (FX 2%, XAU 5% -> 2% by equity); see pack_risk_sizing.
  pack_sizing_result = (
    None if is_scalp_plan
    else pack_risk_sizing(
      cfg_resolved, account_equity=account_equity, risk_leg=risk_leg, stop_price=stop.price, pip_size=pip_size, pip_value_per_lot=pip_value_per_lot,
      risk_scale=risk_scale, auto=True,
    )
  )
  pack_risk_sized = pack_sizing_result is not None
  pack_risk_percent = pack_sizing_result[1] if pack_sizing_result else None
  pack_main_percent = pack_sizing_result[0] if pack_sizing_result else Decimal("1.0")
  base_multiplier = Decimal(str(measured.get("effective_risk_multiplier", match.risk_multiplier)))
  plan_risk_percent = scalp_risk_percent if is_scalp_plan else pack_main_percent
  plan_risk_multiplier = base_multiplier
  size_floored = False
  risk_sized_plan = pack_risk_sized or (is_scalp_plan and scalp_sizing_mode == "risk")
  if risk_scale != 1 or risk_sized_plan:
    # GATE1: only size moves. Risk-sized plans scale their percent, owner-equity-table plans their multiplier (the executor reads the one its sizing mode names).
    # A risk-sized volume below the broker minimum lot is raised to exactly the minimum, scaled or not: the executor refuses such a plan (a small account at 2%).
    leg_pip_value = pip_value_per_lot or getattr(getattr(cfg_resolved, "units", None), "pip_value_per_lot", None)
    leg_stop_pips = _worst_leg_stop_pips(entry, direction, stop.price, pip_size)
    if is_scalp_plan and scalp_sizing_mode == "risk":
      plan_risk_percent, size_floored = _floored_percent(scalp_risk_percent * risk_scale, account_equity, leg_stop_pips, leg_pip_value)
    elif pack_risk_sized:
      plan_risk_percent, size_floored = _floored_percent(pack_main_percent, account_equity, leg_stop_pips, leg_pip_value)
      if size_floored and pack_risk_percent is not None:
        pack_risk_percent = pack_risk_percent + (plan_risk_percent - pack_main_percent)
      pack_main_percent = plan_risk_percent
    elif risk_scale != 1:
      plan_risk_multiplier, size_floored = scale_multiplier(base_multiplier, risk_scale, symbol=str(match.symbol), equity=account_equity)
    if size_floored:
      log.info(
        "live gate size floored to the minimum lot symbol=%s strategy=%s scale=%s effective_risk_percent=%s effective_multiplier=%s",
        match.symbol, match.strategy, risk_scale, plan_risk_percent, plan_risk_multiplier,
      )
  # LOT1: the multipliers reduce the size, never the volume the target ladder needs. Only risk-sized plans of an instrument that declares a floor.
  lot_floor = min_lots_after_multipliers(cfg_resolved) if risk_sized_plan else None
  if lot_floor is not None and account_equity and account_equity > 0:
    leg_pip_value = float(pip_value_per_lot or getattr(getattr(cfg_resolved, "units", None), "pip_value_per_lot", 0) or 0)
    leg_stop_pips = _worst_leg_stop_pips(entry, direction, stop.price, pip_size)
    if leg_pip_value > 0 and leg_stop_pips > 0:
      # The full size: the same budget at risk_scale 1, less the unscaled risk leg.
      base_percent = scalp_risk_percent if is_scalp_plan else pack_risk_sizing(
        cfg_resolved, account_equity=account_equity, stop_price=stop.price, pip_size=pip_size, pip_value_per_lot=pip_value_per_lot, auto=True,
        risk_leg=None if risk_leg is None else replace(risk_leg, lots=full_risk_leg_lots),
      )[0]
      sized = floor_lots(
        scaled_percent=plan_risk_percent, base_percent=base_percent, floor=lot_floor, equity=account_equity, stop_pips=leg_stop_pips, pip_value_per_lot=leg_pip_value,
      )
      if sized.risk_percent is not None:
        if pack_risk_percent is not None:
          pack_risk_percent = pack_risk_percent + (sized.risk_percent - plan_risk_percent)
          pack_main_percent = sized.risk_percent
        plan_risk_percent = sized.risk_percent
      risk_leg_loss = 0.0 if risk_leg is None else float(risk_leg.lots) * abs(float(risk_leg.price) - float(stop.price)) / float(pip_size) * leg_pip_value
      record = {
        "base_lots": float(sized.base_lots),
        "size_multiplier": float(risk_scale),
        "floored_lots": float(sized.floored_lots),
        # What the plan loses at its stop: the ladder's lots from the worst leg, plus the risk leg.
        "effective_risk_percent": round(100.0 * (float(sized.floored_lots) * leg_stop_pips * leg_pip_value + risk_leg_loss) / float(account_equity), 4),
        "target_count": len(targets),
      }
      if sizing_record is not None:
        sizing_record.update(record)
      log.info(
        "auto size symbol=%s strategy=%s plan_id=%s base_lots=%s multiplier=%s floored_lots=%s effective_risk_percent=%s target_count=%s",
        match.symbol, match.strategy, plan_id, record["base_lots"], record["size_multiplier"], record["floored_lots"], record["effective_risk_percent"], record["target_count"],
      )
  risk = TradePlanRisk(
    risk_percent=plan_risk_percent,
    risk_multiplier=plan_risk_multiplier,
    max_volume=max_volume,
    max_group_risk_percent=(
      max(max_group_risk_percent, Decimal(str(pack_risk_percent))) if pack_risk_sized else max_group_risk_percent
    ),
  )

  entry = fit_entry_legs_to_volume(
    entry, symbol=match.symbol, direction=direction, stop_price=stop.price, pip_size=pip_size, account_equity=account_equity, cfg=cfg_resolved,
    risk_sized=pack_risk_sized, main_risk_percent=pack_main_percent, risk_multiplier=risk.risk_multiplier, risk_percent=risk.risk_percent,
    pip_value_per_lot=pip_value_per_lot, deep_legs_first=measured.get("planned_ladder_ratio_profile") == "auto_vc",
  )

  if risk_capped_plan:
    # Last line of defence before publication, over what actually reaches the broker: the legs after rounding, volume-fit rewrites, a market-watch zone's far edge, the risk
    # leg, and an approved measurement that predates the quote or the configuration.
    entry = _enforce_entry_risk(
      entry, stop=stop, match=match, direction=direction, pip_size=pip_size, cap_pips=risk_cap_pips, settings=entry_risk, measured=measured,
    )

  if cfg is None:
    cfg_for_fraction = cfg_resolved
  else:
    cfg_for_fraction = cfg
  first_leg_fraction = Decimal(str(
    cfg_for_fraction.execution.reaction.market_fraction
    or cfg_for_fraction.execution.zone_scaling.first_leg_fraction
    or 0.80
  ))
  if entry.legs:
    leg_ratios = tuple(leg.volume_ratio for leg in entry.legs)
  else:
    remainder = Decimal("1") - first_leg_fraction
    leg_ratios = (first_leg_fraction, remainder)
  entry_distribution = str(measured.get("entry_distribution") or "zone_scale")
  sizing = TradePlanSizing(
    # Owner 2026-09-18: non-scalp stays at its own full equity-table level, unless its pack sizes by risk (FX, 2026-11-06).
    # Scalp keeps its configured equity-table volume multiplier.
    mode=scalp_sizing_mode if is_scalp_plan else "risk" if pack_risk_sized else "equity_table",
    table_version="owner_equity_v1",
    entry_distribution=entry_distribution,
    leg_ratios=leg_ratios,
  )

  plan = TradePlan(
    plan_id=plan_id,
    thesis_id=thesis_id,
    setup_id=setup_id,
    symbol=match.symbol,
    created_at=match.issued_at,
    expires_at=published_expires_at,
    analysis=analysis,
    source_structure=source_structure,
    entry=entry,
    stop=stop,
    targets=targets,
    risk=risk,
    management=management,
    execution_policy=TradePlanExecutionPolicy(
      allow_market=entry.type in {
        ENTRY_TYPE_MARKET,
        ENTRY_TYPE_MARKET_WATCH,
        ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
      },
      allow_limit=entry.type in {
        ENTRY_TYPE_SINGLE_LIMIT,
        ENTRY_TYPE_LIMIT_LADDER,
        ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
      },
      allow_partial_fill=True,
      cancel_on_expiry=True,
    ),
    provenance=TradePlanProvenance(
      analysis_engine_version=analysis_engine_version,
      market_map_id=market_map_id,
      config_fingerprint=config_fingerprint,
      confirmation_source=confirmation_source,
      confirmation_bar_ts=execution_confirmation_bar_ts,
      zone_episode_id=zone_episode_id,
    ),
    sizing=sizing,
    exposure_lane=exposure_lane(str(match.strategy or "")),
  )
  # Convert contract validation failures into TradePlanBuildRejected so the
  # V8 publish path always releases thesis/zone claims (TradePlanError used
  # to bubble out of validate() and leave analysis:active_thesis orphaned).
  from app.autotrade.trade_plan import TradePlanError

  try:
    plan.validate()
  except TradePlanError as exc:
    raise TradePlanBuildRejected(
      "trade_plan_invalid",
      str(exc),
      measured,
    ) from exc
  return plan
