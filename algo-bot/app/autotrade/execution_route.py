"""Deterministic execution-route resolution for strict stop contracts.

Strict autonomous candidates (entry_plan_version >= 1 and stop_plan_version >= 2)
must publish a concrete route: market | single_limit | zone_split. Unresolved
`either` may not carry an exact final-stop contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.autotrade import xau_ladder
from app.autotrade.strategy_taxonomy import (
  is_reaction_strategy,
  is_scalp_strategy,
)

# Legacy/default micro-grid size; production instruments may override it.
SCALP_MICRO_CLIPS = 5

ROUTE_MARKET = "market"
ROUTE_SINGLE_LIMIT = "single_limit"
ROUTE_ZONE_SPLIT = "zone_split"
ROUTE_MARKET_WITH_LIMIT_SCALE = "market_with_limit_scale"
ROUTE_EITHER = "either"

def reaction_market_scale_eligible(*, strategy: str | None = None) -> bool:
  """Key Level / Trendline opt into market-with-limit-scale.

  Demand/Supply keep zone_scale -> limit_ladder; each strategy's catalog row
  decides, not a group it belongs to.
  """
  return bool(strategy) and is_reaction_strategy(str(strategy))


@dataclass(frozen=True)
class ExecutionRoutePlan:
  route: str
  planned_entry_price: float
  planned_leg_entry_prices: tuple[float, ...]
  entry_geometry: str
  routing_reason: str
  valid: bool
  reject_reason: str | None = None
  # DCA-into-zone scale ladder (owner spec): first leg fills at the
  # proximal edge with the larger share; the remaining share only fills at
  # a further, momentum-confirmed price deeper into the zone. Empty for any
  # non-scaled route (market/single_limit) - trade_plan_builder falls back
  # to an equal split across whatever legs it does have in that case.
  planned_leg_volume_ratios: tuple[float, ...] = ()
  # True only when Python has already admitted a trade-direction scalp chase
  # and the old structural zone must not be re-armed by the executor.
  immediate_market: bool = False
  # Machine-readable code of the rejection (``reject_reason`` is its sentence): ``ladder_geometry_unavailable`` when a non-scalp XAU entry cannot be laid out
  # as a valid price ladder. None for every other rejection.
  reject_code: str | None = None


ENTRY_BEYOND_PROJECTED_LINE = "entry_beyond_projected_line"
PROJECTION_STALE = "projection_stale"


def resolve_single_price_route(
  *,
  direction: str,
  price: float,
  executable_quote: float,
  proximity: float,
  valid_until: int | float | None,
  now: float,
  digits: int,
) -> ExecutionRoutePlan:
  """The route of a ONE-PRICE opportunity (TL-LIVE-2): a single resting limit at the projected price, or a refusal. There is no ladder, no second leg, no risk leg and no
  zone: the price is the line, rounded only to the broker's digits.

  The limit is price-protected: a BUY limit at the line fills at the line or better, so a quote just through the line (within ``proximity``) is taken at the quote and
  never above the line, which is the bounded-slippage entry a market order would have to be argued into. It is never chased: a quote beyond the line by more than
  ``proximity`` (BUY below it, SELL above it) means price already left the line, and the opportunity is refused (``entry_beyond_projected_line``). A projection that
  has gone stale (``valid_until`` passed) is refused (``projection_stale``) however good the quote looks.
  """
  side = direction.strip().upper()
  planned = _round_price(float(price), digits)
  quote = float(executable_quote)
  if valid_until is not None and now >= float(valid_until):
    return ExecutionRoutePlan(
      ROUTE_SINGLE_LIMIT, quote, (), "stale", "projected trendline price is stale", False,
      f"the projected line price {planned} was valid until {int(valid_until)} and is stale (now {int(now)}); it is not repriced",
      reject_code=PROJECTION_STALE,
    )
  tolerance = max(0.0, float(proximity)) + 1e-9
  beyond = quote < planned - tolerance if side == "BUY" else quote > planned + tolerance
  if beyond:
    return ExecutionRoutePlan(
      ROUTE_SINGLE_LIMIT, quote, (), "beyond", "price already left the projected line", False,
      f"the live quote {quote} is beyond the projected line {planned} by more than the {proximity:g} proximity; the entry is never chased",
      reject_code=ENTRY_BEYOND_PROJECTED_LINE,
    )
  if side == "BUY":
    geometry = "at_line" if quote <= planned else "above_line"
  else:
    geometry = "at_line" if quote >= planned else "below_line"
  return ExecutionRoutePlan(
    ROUTE_SINGLE_LIMIT, planned, (planned,), geometry, "execution policy: single price at the projected trendline", True,
  )


def _round_price(value: float, digits: int) -> float:
  quant = Decimal("1").scaleb(-max(0, digits))
  return float(
    Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP)
  )


def risk_targeted_entry_price(
  *,
  direction: str,
  structural_stop: float,
  zone_low: float,
  zone_high: float,
  target_risk_pips: float,
  pip_size: float,
  digits: int,
) -> float:
  """Entry price within ``[zone_low, zone_high]`` closest to a real
  ``target_risk_pips`` distance from the actual structural stop.

  2026-09-15 (owner-reported, XAU only): entry price used to come purely
  from zone geometry (the near edge / midpoint), with zero awareness of
  the risk distance that entry would produce against the real structural
  stop - the stop envelope (``execution.reaction.stop_min_pips``/
  ``stop_max_pips``) only ever clamped the STOP afterward. This picks the
  entry instead, so risk lands near the target up front. ``structural_stop``
  must be the real stop (mirrors ``_plan_base_stop``'s raw structural
  stop - structure_swing offset by the ATR buffer, before any wick/
  opposing-zone push), independent of which entry within the zone is
  chosen.

  Best-effort: when the zone's own span can't reach ``target_risk_pips``
  from the stop (too tight or too wide), returns whichever zone edge gets
  closest instead of rejecting - the caller's own stop envelope remains
  the final backstop.
  """
  side = str(direction).upper()
  low = min(zone_low, zone_high)
  high = max(zone_low, zone_high)
  target_distance = float(target_risk_pips) * float(pip_size)
  desired = (
    structural_stop + target_distance
    if side == "BUY"
    else structural_stop - target_distance
  )
  clamped = min(max(desired, low), high)
  return _round_price(clamped, digits)


def zone_split_qualifies(
  *,
  zone_low: float,
  zone_high: float,
  atr: float,
  zone_fill_enabled: bool,
  zone_fill_min_atr: float,
) -> bool:
  if not zone_fill_enabled or atr <= 0:
    return False
  width = abs(zone_high - zone_low)
  return width >= max(0.0, zone_fill_min_atr) * atr


def _scale_ladder_legs(
  *,
  side: str,
  low: float,
  high: float,
  proximal: float,
  atr: float,
  scale_step_atr: float,
  digits: int,
) -> tuple[float, float]:
  """DCA-into-zone ladder (owner spec): leg 2 sits one momentum-confirmed
  step deeper into the zone than the proximal edge, capped at the far edge
  so it never falls outside the confirmed zone. A resting limit order at
  this price only fills if price actually travels there - "momentum
  confirmed" falls naturally out of it being a real limit order, no
  separate live momentum check is needed.
  """
  far = low if side == "BUY" else high
  step_price = max(0.0, scale_step_atr) * max(0.0, atr)
  if side == "BUY":
    second_leg = max(far, proximal - step_price)
  else:
    second_leg = min(far, proximal + step_price)
  return (
    _round_price(proximal, digits),
    _round_price(second_leg, digits),
  )


def _deeper_second_leg(
  *,
  side: str,
  low: float,
  high: float,
  proximal: float,
  anchor: float,
  atr: float,
  scale_step_atr: float,
  digits: int,
) -> float:
  """Leg 2 price: the DEEPER of the structural-price ladder and the
  quote-safe ladder (lower for BUY, higher for SELL).

  Leg 2 anchors off ``proximal`` so it keeps the better structural price
  (ENTRY_LOGIC_REVIEW_2026-09-17), but once price is already inside the
  zone that structural edge can sit on the wrong side of the market - a BUY
  zone whose near edge is above the current quote gives a "deeper" leg
  ABOVE the quote, i.e. a marketable limit that fills instantly at the same
  price as leg 1 (owner-reported live 2026-09-21: XAU reaction BUY,
  L1 and L2 both filled at 4346.83). Taking the deeper of the two ladders
  guarantees leg 2 is never closer to the market than the quote-anchored
  ladder would have put it.
  """
  from_proximal = _scale_ladder_legs(
    side=side, low=low, high=high, proximal=proximal,
    atr=atr, scale_step_atr=scale_step_atr, digits=digits,
  )[1]
  from_anchor = _scale_ladder_legs(
    side=side, low=low, high=high, proximal=anchor,
    atr=atr, scale_step_atr=scale_step_atr, digits=digits,
  )[1]
  return min(from_proximal, from_anchor) if side == "BUY" else max(
    from_proximal, from_anchor,
  )


# Owner decision 2026-11-06 (X3, 23 Nov: 20/20/60 for the non-scalp Auto ladder, ``execution.xau_ladder.auto_ratios``): an XAU setup divides its entry volume 60% / 20% / 20% over three prices one price unit apart (xau_ladder.price_ladder, shared with
# Manual /algo), from the shallow edge (or the live quote when it is inside the zone) toward the zone's far edge.
XAU_LADDER_RATIOS = xau_ladder.LADDER_RATIOS


def _xau_price_ladder(
  *,
  side: str,
  start: float,
  low: float,
  high: float,
  digits: int,
  pip_size: float,
  settings: xau_ladder.LadderSettings,
  auto_ratios: bool = False,
) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
  """Entry prices and volume ratios of the XAU ladder inside [low, high] (see xau_ladder.price_ladder), or None when no valid ladder (two or more distinct prices at
  least the minimum spacing apart, all inside the zone) fits."""
  far = low if side == "BUY" else high
  anchor = min(high, max(low, start))
  if auto_ratios and not settings.spread_across_zone:
    # Owner 30 Nov 2026: a non-scalp XAU Auto ladder is ALWAYS three legs, 60% / 20% / 20%, one price step apart from L1 toward the stop. The published
    # zone never limits the legs (a zone, or what is left of it beyond the live quote, thinner than two steps used to give a 60/40 two-leg ladder or none),
    # and the stop is never moved for them.
    step = float(settings.min_spacing_price(pip_size))
    far = anchor - 2 * step if side == "BUY" else anchor + 2 * step
  try:
    return xau_ladder.price_ladder(
      side, anchor, far, digits=digits, pip_size=pip_size, settings=settings, strict=True,
      ratios=settings.auto_ratio_table() if auto_ratios else None,  # X3: only a non-scalp Auto ladder asks for the Auto split
    )
  except xau_ladder.LadderGeometryUnavailable:
    return None


def resolve_execution_route_plan(
  *,
  direction: str,
  order_type_preference: str,
  entry_distribution: str,
  executable_quote: float,
  zone_low: float,
  zone_high: float,
  atr: float,
  zone_fill_enabled: bool = False,
  zone_fill_min_atr: float = 0.5,
  inside_zone_market_entry_enabled: bool = True,
  single_entry_market_inside: bool = False,
  zone_fill_fallback_enabled: bool = True,
  digits: int = 2,
  allow_either: bool = False,
  scale_first_leg_fraction: float = 0.80,
  scale_step_atr: float = 0.5,
  reaction_scale_enabled: bool = False,
  reaction_market_fraction: float = 0.80,
  reaction_scale_fraction: float = 0.20,
  reaction_scale_step_atr: float | None = None,
  reaction_scale_invalid_policy: str = "single_market",
  strategy: str | None = None,
  entry_clips: int = SCALP_MICRO_CLIPS,
  structural_stop: float | None = None,
  target_risk_pips: float | None = None,
  pip_size: float | None = None,
  manual_xau_ladder: bool = False,
  ladder_settings: xau_ladder.LadderSettings | None = None,
) -> ExecutionRoutePlan:
  """Resolve a concrete route mirroring AutoTradeEngine.ResolveExecutionRoute.

  ``structural_stop``/``target_risk_pips``/``pip_size`` are optional and,
  when all three are given, replace the anchor entry (``proximal`` below)
  with ``risk_targeted_entry_price`` - see that function's docstring. Any
  one missing keeps today's pure zone-geometry anchor unchanged. The explicit
  ``manual_xau_ladder`` switch is the only path that adopts Manual Algo's
  shallow/deep geometry; FX callers never set it.
  """
  preference = (order_type_preference or "").strip().lower()
  distribution = (entry_distribution or "").strip().lower()
  side = direction.strip().upper()
  quote = float(executable_quote)
  low = float(min(zone_low, zone_high))
  high = float(max(zone_low, zone_high))
  # ZL-1: the zone is the zone the analysis engine published. It is never stretched toward the stop to make a ladder fit (a zone that is too thin to hold one is
  # refused upstream: entry_zone_below_minimum_width), and the structural invalidation never moves for it.
  ladder = ladder_settings or xau_ladder.LadderSettings()
  ladder_pip = float(pip_size) if pip_size else float(xau_ladder.XAU_PIP_SIZE)
  scalp = is_scalp_strategy(str(strategy or ""))
  # A non-scalp XAU entry is a price ladder or nothing: never one entry, never repeated prices.
  ladder_required = bool(manual_xau_ladder and zone_fill_enabled and not scalp)
  split_ok = zone_split_qualifies(
    zone_low=low,
    zone_high=high,
    atr=atr,
    zone_fill_enabled=zone_fill_enabled,
    zone_fill_min_atr=zone_fill_min_atr,
  )
  proximal = high if side == "BUY" else low
  if (
    structural_stop is not None
    and target_risk_pips is not None
    and pip_size is not None
  ):
    proximal = risk_targeted_entry_price(
      direction=side,
      structural_stop=float(structural_stop),
      zone_low=low,
      zone_high=high,
      target_risk_pips=float(target_risk_pips),
      pip_size=float(pip_size),
      digits=digits,
    )
  midpoint = _round_price((low + high) / 2.0, digits)
  first_leg_fraction = min(1.0, max(0.0, scale_first_leg_fraction))
  leg_ratios = (first_leg_fraction, round(1.0 - first_leg_fraction, 6))
  manual_xau_legs: tuple[float, ...] | None = None
  manual_xau_ratios: tuple[float, ...] = (0.80, 0.20)
  if manual_xau_ladder:
    # The ladder starts at the shallow edge while price has not reached it, and at the live quote once price is inside the zone: a leg priced through the market
    # is not a resting order, it fills at once at the same price as its neighbour (production 2026-09-21: L1 and L2 both filled at 4346.83). Price already beyond the
    # zone's far edge leaves no zone to lay a ladder in.
    if side == "BUY":
      ladder_start = None if quote < low else min(high, quote)
    else:
      ladder_start = None if quote > high else max(low, quote)
    zone_ladder = (
      None if ladder_start is None
      else _xau_price_ladder(side=side, start=ladder_start, low=low, high=high, digits=digits, pip_size=ladder_pip, settings=ladder, auto_ratios=not scalp)
    )
    if zone_ladder is not None:
      manual_xau_legs, manual_xau_ratios = zone_ladder
  # Owner rule 2026-11-06: an XAU setup always divides its volume (60/20/20 over three prices one price unit apart) and never enters the full volume at one
  # price. The ATR minimum (zone_fill_min_atr) used to refuse the split when widening the zone was capped at half the distance to the stop (XAU order block
  # 4041.42-4044.42, M15 ATR 7.23: minimum 3.61, widened width 3.50), so the setup collapsed to one single-leg market entry with no risk leg. The ladder is
  # used whenever it has at least two prices; the zone-fill switch still turns the whole ladder off.
  if manual_xau_legs is not None and zone_fill_enabled:
    split_ok = True
  geometry = (
    "inside"
    if low <= quote <= high
    else "below" if quote < low else "above"
  )
  def _ladder_unavailable(detail: str) -> ExecutionRoutePlan:
    return ExecutionRoutePlan(
      ROUTE_ZONE_SPLIT,
      quote,
      (),
      geometry,
      "XAU price ladder unavailable",
      False,
      f"no valid XAU price ladder fits the zone {low}-{high} ({detail}): at least two distinct prices "
      f"{ladder.min_spacing_pips} pips apart inside the zone are required; the zone is not widened and a non-scalp entry is never one price",
      reject_code=xau_ladder.LADDER_UNAVAILABLE,
    )

  if ladder_required and manual_xau_legs is None:
    return _ladder_unavailable("the zone, or what is left of it between the live quote and its far edge, is too shallow")

  # A resting limit at the raw zone edge only makes sense while price has
  # not reached it yet - once price has already traded through the near
  # edge (geometry inside/overshot), that price sits on the wrong side of
  # the market for a limit order to rest there (a SELL limit below the
  # current quote, or a BUY limit above it, is not a valid resting order).
  # Snap the anchor to the current quote in that case so leg 1 fills as an
  # immediate/marketable entry instead of a stuck, unplaceable order.
  if inside_zone_market_entry_enabled:
    scale_entry_anchor = (
      (min(quote, high) if geometry != "above" else proximal)
      if side == "BUY"
      else (max(quote, low) if geometry != "below" else proximal)
    )
  else:
    scale_entry_anchor = proximal

  reaction_scale_ok = (
    reaction_scale_enabled
    and reaction_market_scale_eligible(strategy=strategy)
    and distribution in {"zone_scale", "reaction_scale", "either", ""}
  )
  reaction_step = (
    scale_step_atr if reaction_scale_step_atr is None else reaction_scale_step_atr
  )
  reaction_market_frac = min(1.0, max(0.0, reaction_market_fraction))
  reaction_scale_frac = min(1.0, max(0.0, reaction_scale_fraction))
  if abs(reaction_market_frac + reaction_scale_frac - 1.0) > 1e-6:
    reaction_scale_frac = round(1.0 - reaction_market_frac, 6)
  reaction_ratios = (reaction_market_frac, reaction_scale_frac)

  def _market_with_limit_scale_plan() -> ExecutionRoutePlan | None:
    if not reaction_scale_ok:
      return None
    if not split_ok:
      policy = (reaction_scale_invalid_policy or "single_market").strip().lower()
      if policy == "single_market" or zone_fill_fallback_enabled:
        return ExecutionRoutePlan(
          ROUTE_MARKET,
          _round_price(quote, digits),
          (),
          geometry,
          "reaction scale unqualified; single market fallback",
          True,
        )
      return ExecutionRoutePlan(
        ROUTE_MARKET_WITH_LIMIT_SCALE,
        quote,
        (),
        geometry,
        "reaction scale required but unqualified",
        False,
        "execution policy requires unavailable market_with_limit_scale",
      )
    # Confirmed in-zone (or zone-scale reaction selected): L1 market at live
    # quote, L2 resting limit one step deeper into the zone. L2 always
    # anchors off `proximal` (the risk-targeted price for XAU, or the
    # zone's own far/better edge otherwise) - never the quote-collapsed
    # `scale_entry_anchor`, which exists only to keep L1 fillable once
    # price is already inside the zone. Owner-reported 2026-09:
    # market_with_limit_scale was silently discarding a correctly-computed
    # risk-targeted/zone-edge price for L2, clustering both legs at the
    # live quote instead - see ENTRY_LOGIC_REVIEW_2026-09-17.md.
    # L1 reference price is the live quote (not a limit); L2 is deeper limit.
    l1_price = _round_price(quote, digits)
    if manual_xau_legs is not None:
      # A confirmed XAU reaction can arrive after price has already crossed the shallow edge and the original midpoint. The ladder is laid over the still-untraded
      # part of the zone, from the live quote to the far edge, with every price the minimum apart (production 2026-10-02: SELL L1 4185.51, L2 4185.90 inside a
      # 4183.28-4187.19 zone clustered both entries; reusing a level price already crossed makes a marketable L2 that fills with L1). When the untraded part
      # cannot hold the ladder the plan is refused: it is never collapsed into one entry.
      quote_ladder = _xau_price_ladder(side=side, start=quote, low=low, high=high, digits=digits, pip_size=ladder_pip, settings=ladder, auto_ratios=not scalp)
      if quote_ladder is not None:
        quote_prices, quote_ratios = quote_ladder
        return ExecutionRoutePlan(
          ROUTE_MARKET_WITH_LIMIT_SCALE,
          quote_prices[0],
          quote_prices,
          geometry,
          "execution policy: XAU live-zone price ladder",
          True,
          planned_leg_volume_ratios=quote_ratios,
        )
      if ladder_required:
        return _ladder_unavailable("the untraded part of the zone below the live quote is too shallow")
      l2_price = _round_price((quote + (low if side == "BUY" else high)) / 2.0, digits)
    else:
      l2_price = _deeper_second_leg(
        side=side, low=low, high=high, proximal=proximal,
        anchor=scale_entry_anchor, atr=atr,
        scale_step_atr=reaction_step, digits=digits,
      )
    if l1_price == l2_price:
      policy = (reaction_scale_invalid_policy or "single_market").strip().lower()
      if policy == "single_market":
        return ExecutionRoutePlan(
          ROUTE_MARKET,
          l1_price,
          (),
          geometry,
          "reaction scale L2 coincides with L1; single market fallback",
          True,
        )
    return ExecutionRoutePlan(
      ROUTE_MARKET_WITH_LIMIT_SCALE,
      l1_price,
      (l1_price, l2_price),
      geometry,
      (
        "execution policy: XAU live-zone midpoint ladder"
        if manual_xau_legs is not None
        else "execution policy: reaction market_with_limit_scale"
      ),
      True,
      planned_leg_volume_ratios=(
        manual_xau_ratios if manual_xau_legs is not None else reaction_ratios
      ),
    )

  if is_scalp_strategy(str(strategy or "")):
    # Trade-direction chase: quote already past the proximal edge. A micro-
    # grid into the abandoned zone rests L2–Ln on the wrong side of a
    # continuation (live 2026-08-21 HFS range scalp SELL: L1 0.04 filled,
    # L2–L5 cancelled before_tp). Book full market so size rides the move.
    chase_away = (
      (side == "SELL" and geometry == "below")
      or (side == "BUY" and geometry == "above")
    )
    # Non-M1 XAU range scalps still use the Manual Algo entry contract:
    # execute the shallow/current leg and leave a deeper limit working over
    # the untraded part of the zone.  The old scalp short-circuit returned a
    # single market leg before ``manual_xau_ladder`` could be used, which is
    # why production range-scalp plans carried ``leg_ratios`` metadata but an
    # empty ``entry.legs`` array.  M1 chase scalps deliberately remain
    # single-market and are excluded by ``manual_xau_ladder``.
    if manual_xau_ladder and split_ok:
      scalp_ladder = _xau_price_ladder(side=side, start=quote, low=low, high=high, digits=digits, pip_size=ladder_pip, settings=ladder)
      if scalp_ladder is not None:
        quote_prices, quote_ratios = scalp_ladder
        return ExecutionRoutePlan(
          ROUTE_MARKET_WITH_LIMIT_SCALE,
          quote_prices[0],
          quote_prices,
          geometry,
          "scalp: XAU price ladder",
          True,
          planned_leg_volume_ratios=quote_ratios,
          immediate_market=True,
        )
    # Scalp: single-leg market only (no micro-grid) - fast, simple
    # execution matters more than entry-price optimality for a scalp.
    # 2026-09-08 (owner-reported bad technique entries): technique
    # strategies (FVG/OB/IFVG/CRT/supply_demand/…) used to share this
    # single-leg-market restriction too, forcing every technique setup to
    # fill immediately at whatever price confirmation landed on rather
    # than using their own declared zone_scale/limit policy - a 2026-08-26
    # workaround for a GROUP RECOVERY REQUIRED false-positive
    # (v8:a80bf164…, an SL'd leg's deal lookup returning Unknown while a
    # sibling leg was still open) that TradePlanRuntime.ClassifyCloseReason/
    # ExitBeyondProtectiveStop has since fixed generally (ctrader-engine,
    # not entry-type-specific) - technique strategies now fall through to
    # their own policy below instead.
    reason = (
      "scalp chase: full market (micro-grid would rest into abandoned zone)"
      if chase_away
      else "scalp: single-leg market (no micro-grid)"
    )
    return ExecutionRoutePlan(
      ROUTE_MARKET,
      _round_price(quote, digits),
      (),
      geometry,
      reason,
      True,
      immediate_market=True,
    )

  if preference == "market":
    # In-zone reaction: L1 market + deeper L2 limit (not a resting ladder).
    if reaction_scale_ok and geometry == "inside":
      scaled = _market_with_limit_scale_plan()
      if scaled is not None:
        return scaled
    # XAU never enters its full volume at one price: market L1 now, limit L2 halfway from the quote to the far edge of the zone.
    if manual_xau_ladder and split_ok and geometry == "inside":
      market_ladder = _xau_price_ladder(side=side, start=quote, low=low, high=high, digits=digits, pip_size=ladder_pip, settings=ladder, auto_ratios=not scalp)
      if market_ladder is None and ladder_required:
        return _ladder_unavailable("the untraded part of the zone below the live quote is too shallow")
      if market_ladder is not None:
        quote_prices, quote_ratios = market_ladder
        return ExecutionRoutePlan(
          ROUTE_MARKET_WITH_LIMIT_SCALE,
          quote_prices[0],
          quote_prices,
          geometry,
          "execution policy: XAU market ladder (never one full-volume entry)",
          True,
          planned_leg_volume_ratios=quote_ratios,
        )
    if distribution in {"zone_split", "zone_scale"}:
      return ExecutionRoutePlan(
        ROUTE_ZONE_SPLIT,
        quote,
        (),
        geometry,
        f"market cannot use {distribution}",
        False,
        f"market order cannot use {distribution} entry distribution",
      )
    return ExecutionRoutePlan(
      ROUTE_MARKET,
      _round_price(quote, digits),
      (),
      geometry,
      "execution policy: market",
      True,
    )

  if preference == "limit":
    # FX's single-best-entry contract is intentionally not a marketable
    # limit at the quote. A true market route fills once against the current
    # bid/ask and cannot leave a second entry leg behind. Outside the zone,
    # the single-limit branch below still waits at the proximal boundary.
    if (
      distribution == "single"
      and single_entry_market_inside
      and geometry == "inside"
    ):
      return ExecutionRoutePlan(
        ROUTE_MARKET,
        _round_price(quote, digits),
        (),
        geometry,
        "execution policy: single best in-zone market",
        True,
      )
    # Only force market_with_limit_scale once price is already inside the
    # zone. Outside approaches keep the resting limit / DCA ladder path.
    if reaction_scale_ok and geometry == "inside":
      scaled = _market_with_limit_scale_plan()
      if scaled is not None:
        return scaled
    # Owner 25 Nov 2026 (XAU FVG SELL 3535.24-3538.33 confirmed with the bid already at 3536.67: the ladder rested 3537.00 / 3538.00 limits above the market and
    # waited): once price is inside the zone the analysis engine published, an XAU zone entry goes in at once. L1 is a market order at the live quote and the
    # deeper legs rest as limits one price step apart toward the far edge of the same zone (the 60/20/20 split, spacing and risk leg unchanged). Outside the zone
    # nothing changes: the ladder still rests at the zone's own edge. Rollback: execution.entry.inside_zone_market_entry_enabled false.
    if manual_xau_ladder and split_ok and geometry == "inside" and inside_zone_market_entry_enabled and not scalp:
      inside_ladder = _xau_price_ladder(side=side, start=quote, low=low, high=high, digits=digits, pip_size=ladder_pip, settings=ladder, auto_ratios=True)
      if inside_ladder is None and ladder_required:
        return _ladder_unavailable("the untraded part of the zone beyond the live quote is too shallow")
      if inside_ladder is not None:
        inside_prices, inside_ratios = inside_ladder
        return ExecutionRoutePlan(
          ROUTE_MARKET_WITH_LIMIT_SCALE,
          inside_prices[0],
          inside_prices,
          geometry,
          "execution policy: XAU in-zone market entry (L1 market now, deeper legs as limits)",
          True,
          planned_leg_volume_ratios=inside_ratios,
        )
    if distribution in {"zone_split", "zone_scale"} or (
      distribution == "either" and split_ok
    ):
      if not split_ok:
        if zone_fill_fallback_enabled:
          return ExecutionRoutePlan(
            ROUTE_MARKET,
            _round_price(quote, digits),
            (),
            geometry,
            "zone-fill unavailable; single-entry fallback",
            True,
          )
        return ExecutionRoutePlan(
          ROUTE_ZONE_SPLIT,
          quote,
          (),
          geometry,
          "zone_split required but unqualified",
          False,
          "execution policy requires unavailable zone_split limit capability",
        )
      if distribution == "zone_scale":
        if manual_xau_legs is not None:
          return ExecutionRoutePlan(
            ROUTE_ZONE_SPLIT,
            manual_xau_legs[0],
            manual_xau_legs,
            geometry,
            "execution policy: Manual Algo XAU shallow/deep ladder",
            True,
            planned_leg_volume_ratios=manual_xau_ratios,
          )
        # Leg 2's step-basis is `proximal` (the risk-targeted/zone-edge
        # price), not the quote-collapsed `scale_entry_anchor` - passing
        # the quote here (the pre-fix behavior) both discards the better
        # price AND, once geometry is "inside", can hand leg 2 a step
        # computed from the wrong side of the market. Leg 1 stays
        # `scale_entry_anchor` deliberately - it must remain a valid,
        # likely-marketable resting price once price is already inside the
        # zone (see the comment above `scale_entry_anchor`'s definition);
        # `_scale_ladder_legs`'s own first return value (== its `proximal`
        # argument verbatim) is not reused for that reason.
        legs = (
          _round_price(scale_entry_anchor, digits),
          _deeper_second_leg(
            side=side, low=low, high=high, proximal=proximal,
            anchor=scale_entry_anchor, atr=atr,
            scale_step_atr=scale_step_atr, digits=digits,
          ),
        )
        return ExecutionRoutePlan(
          ROUTE_ZONE_SPLIT,
          legs[0],
          legs,
          geometry,
          "execution policy: DCA zone scale",
          True,
          planned_leg_volume_ratios=leg_ratios,
        )
      legs = manual_xau_legs or (_round_price(proximal, digits), midpoint)
      return ExecutionRoutePlan(
        ROUTE_ZONE_SPLIT,
        legs[0],
        legs,
        geometry,
        "execution policy: zone split",
        True,
        planned_leg_volume_ratios=(
          manual_xau_ratios if manual_xau_legs is not None else ()
        ),
      )
    # single limit
    if side == "BUY":
      limit = min(quote, high) if geometry != "above" else proximal
      if quote > high and not inside_zone_market_entry_enabled:
        limit = high
    else:
      limit = max(quote, low) if geometry != "below" else proximal
      if quote < low and not inside_zone_market_entry_enabled:
        limit = low
    price = _round_price(float(limit), digits)
    return ExecutionRoutePlan(
      ROUTE_SINGLE_LIMIT,
      price,
      (price,),
      geometry,
      "execution policy: single limit",
      True,
    )

  # preference == either (or unknown)
  if allow_either:
    return ExecutionRoutePlan(
      ROUTE_EITHER,
      _round_price(quote, digits),
      (),
      geometry,
      "legacy uncommitted either",
      True,
    )
  if reaction_scale_ok and geometry == "inside":
    scaled = _market_with_limit_scale_plan()
    if scaled is not None:
      return scaled
  if split_ok and distribution in {"zone_split", "zone_scale", "either", ""}:
    if distribution == "zone_scale":
      if manual_xau_legs is not None:
        return ExecutionRoutePlan(
          ROUTE_ZONE_SPLIT,
          manual_xau_legs[0],
          manual_xau_legs,
          geometry,
          "resolved either → Manual Algo XAU shallow/deep ladder",
          True,
          planned_leg_volume_ratios=manual_xau_ratios,
        )
      # Same fix as the two zone_scale branches above: leg 2 steps from
      # `proximal`, leg 1 stays the quote-safe `scale_entry_anchor`.
      legs = (
        _round_price(scale_entry_anchor, digits),
        _deeper_second_leg(
          side=side, low=low, high=high, proximal=proximal,
          anchor=scale_entry_anchor, atr=atr,
          scale_step_atr=scale_step_atr, digits=digits,
        ),
      )
      return ExecutionRoutePlan(
        ROUTE_ZONE_SPLIT,
        legs[0],
        legs,
        geometry,
        "resolved either → DCA zone scale",
        True,
        planned_leg_volume_ratios=leg_ratios,
      )
    legs = manual_xau_legs or (_round_price(proximal, digits), midpoint)
    return ExecutionRoutePlan(
      ROUTE_ZONE_SPLIT,
      legs[0],
      legs,
      geometry,
      "resolved either → zone split",
      True,
      planned_leg_volume_ratios=(
        manual_xau_ratios if manual_xau_legs is not None else leg_ratios
      ),
    )
  return ExecutionRoutePlan(
    ROUTE_MARKET,
    _round_price(quote, digits),
    (),
    geometry,
    "resolved either → market",
    True,
  )
