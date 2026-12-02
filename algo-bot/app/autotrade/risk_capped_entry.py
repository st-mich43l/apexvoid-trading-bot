"""RC-1: the Algo Bot's execution risk ceiling and the entry-zone refinement that serves it.

Analysis Engine publishes technically valid opportunities whose entry-to-invalidation distance can exceed the execution ceiling of an instrument (standard XAU: 50
pips). The Algo Bot owns execution, so it refines the entry zone BEFORE it rejects the opportunity: the executable zone is the intersection of the zone Go found
and the interval of prices whose distance to the structural invalidation is within the ceiling. Nothing here moves the invalidation toward price, stretches the
technical zone, or invents a score; the only inputs are Go's zone, Go's invalidation, the configured ceiling and the broker's tick.

Everything is exact Decimal arithmetic (a 50.000000000001-pip float is not a 50-pip stop). The stop is rounded OUTWARD (away from price) to the broker's tick, the
refined zone INWARD (toward the stop), so a rounding can never make a trade riskier than the ceiling allows.

The ceiling is measured on the FURTHEST executable entry leg (every leg individually, the risk leg included), never on the volume-weighted average. Corrected 2 Dec 2026
(owner): the furthest leg is the shallow one, the stop is exactly the ceiling from it (a nearer structural invalidation is moved OUT by the planner, never in), the ladder is always
three legs and the risk leg always sits 15 pips from the stop; the refined zone's width never refuses a plan unless ``minimum_entry_zone_width_pips`` is set above 0 (it ships at 0).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

# Reason codes (measured/diagnostic payloads and rejection codes).
RISK_REFINED = "risk_capped_entry_refined"
RISK_UNCHANGED = "risk_capped_entry_unchanged"
RISK_ZONE_UNAVAILABLE = "risk_capped_entry_zone_unavailable"
RISK_WAITING_RETEST = "risk_capped_entry_waiting_retest"
RISK_BELOW_MINIMUM_WIDTH = "risk_capped_entry_below_minimum_width"
RISK_LADDER_UNAVAILABLE = "risk_capped_ladder_unavailable"
RISK_EXCEEDED_AFTER_ROUNDING = "risk_cap_exceeded_after_rounding"
RISK_EXCEEDED_AT_SUBMISSION = "risk_cap_exceeded_at_submission"
# The ceiling is exceeded by the geometry itself (refinement disabled, or a final check found a leg past the ceiling at a stage that has no better name).
RISK_CAP_EXCEEDED = "xau_execution_stop_cap_exceeded"

# Rejection codes the planner and the worker treat as a refusal of THIS plan (never a crash).
RISK_REJECTION_CODES = frozenset({
  RISK_ZONE_UNAVAILABLE,
  RISK_BELOW_MINIMUM_WIDTH,
  RISK_LADDER_UNAVAILABLE,
  RISK_EXCEEDED_AFTER_ROUNDING,
  RISK_EXCEEDED_AT_SUBMISSION,
  RISK_CAP_EXCEEDED,
})

MODE_ENFORCE = "enforce"
MODE_OFF = "off"
_MODES = (MODE_ENFORCE, MODE_OFF)
_KNOWN_KEYS = frozenset({
  "mode", "refinement_enabled", "maximum_stop_pips", "minimum_entry_zone_width_pips", "preserve_structural_invalidation", "enforce_per_leg",
  "enforce_before_submission", "allow_entry_zone_expansion",
})


class EntryRiskConfigError(ValueError):
  """``execution.entry_risk`` is invalid. It fails loading (or the plan), never a silent fallback to a default ceiling."""


def _d(value: Any) -> Decimal:
  if isinstance(value, Decimal):
    result = value
  elif isinstance(value, float):
    result = Decimal(repr(value))
  else:
    result = Decimal(str(value))
  if not result.is_finite():
    raise ValueError("non-finite execution geometry")
  return result


@dataclass(frozen=True)
class EntryRiskSettings:
  """``execution.entry_risk`` (config/execution.yml, overridden per instrument pack).

  ``mode: off`` (the default everywhere except the XAU pack) leaves every existing limit of an instrument untouched. ``preserve_structural_invalidation`` and
  ``enforce_per_leg`` are invariants of this feature (the code has no path that tightens a structural stop or averages legs), and ``allow_entry_zone_expansion`` is
  always false (a zone is never stretched to manufacture a valid one): the configuration refuses the other value rather than ignoring it.
  """

  mode: str = MODE_OFF
  refinement_enabled: bool = True
  maximum_stop_pips: Decimal = Decimal("50")
  minimum_entry_zone_width_pips: Decimal = Decimal("0")
  enforce_before_submission: bool = True

  @property
  def enforced(self) -> bool:
    return self.mode == MODE_ENFORCE

  def cap_pips(self, narrower: Any = None) -> Decimal:
    """The effective ceiling: this one, or a stricter ceiling a caller already holds (never a wider one)."""
    cap = self.maximum_stop_pips
    if narrower is None:
      return cap
    other = _d(narrower)
    return other if 0 < other < cap else cap


def parse_entry_risk(section: Any) -> EntryRiskSettings:
  """Validate an ``entry_risk`` mapping (or ConfigNode). ``None`` is the default (mode off)."""
  if section is None:
    return EntryRiskSettings()
  if hasattr(section, "to_dict") and not isinstance(section, Mapping):
    section = section.to_dict()
  elif not isinstance(section, Mapping):
    section = {key: getattr(section, key) for key in _KNOWN_KEYS if hasattr(section, key)}
  unknown = sorted(set(section) - _KNOWN_KEYS)
  if unknown:
    raise EntryRiskConfigError(f"execution.entry_risk has unknown keys {unknown}")
  mode = str(section.get("mode", MODE_OFF)).strip().lower()
  if mode not in _MODES:
    raise EntryRiskConfigError(f"execution.entry_risk.mode must be one of {list(_MODES)}, got {section.get('mode')!r}")

  def flag(key: str, default: bool) -> bool:
    value = section.get(key, default)
    if not isinstance(value, bool):
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be true or false, got {value!r}")
    return value

  def number(key: str, default: str, *, positive: bool) -> Decimal:
    raw = section.get(key, default)
    if isinstance(raw, bool):
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be a number, got {raw!r}")
    try:
      value = _d(raw)
    except (ValueError, ArithmeticError):
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be a number, got {raw!r}") from None
    if (positive and value <= 0) or value < 0:
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be {'> 0' if positive else '>= 0'}, got {raw!r}")
    return value

  if not flag("preserve_structural_invalidation", True):
    raise EntryRiskConfigError("execution.entry_risk.preserve_structural_invalidation must be true: the structural stop is never tightened to meet a ceiling")
  if not flag("enforce_per_leg", True):
    raise EntryRiskConfigError("execution.entry_risk.enforce_per_leg must be true: the ceiling applies to every executable leg, not to an average")
  if flag("allow_entry_zone_expansion", False):
    raise EntryRiskConfigError("execution.entry_risk.allow_entry_zone_expansion must be false: a zone is never stretched to manufacture a valid one")
  return EntryRiskSettings(
    mode=mode,
    refinement_enabled=flag("refinement_enabled", True),
    maximum_stop_pips=number("maximum_stop_pips", "50", positive=True),
    minimum_entry_zone_width_pips=number("minimum_entry_zone_width_pips", "0", positive=False),
    enforce_before_submission=flag("enforce_before_submission", True),
  )


def entry_risk_settings(cfg: Any | None) -> EntryRiskSettings:
  """The settings of an instrument context (``execution.entry_risk``, with the instrument pack's override merged in)."""
  return parse_entry_risk(getattr(getattr(cfg, "execution", None), "entry_risk", None))


@dataclass(frozen=True)
class RefinedZone:
  """The outcome of refining one entry zone. ``ok`` False means the opportunity has no executable zone under the ceiling (``reason`` says why)."""

  ok: bool
  reason: str
  low: Decimal
  high: Decimal
  stop: Decimal
  original_low: Decimal
  original_high: Decimal
  original_max_risk_pips: Decimal
  refined_max_risk_pips: Decimal
  width_pips: Decimal
  detail: str = ""

  @property
  def changed(self) -> bool:
    return (self.low, self.high) != (self.original_low, self.original_high)

  @property
  def risk_reduction_pips(self) -> Decimal:
    return self.original_max_risk_pips - self.refined_max_risk_pips

  def measured(self) -> dict[str, Any]:
    return {
      "risk_capped_entry_reason": self.reason,
      "original_entry_zone_low": float(self.original_low),
      "original_entry_zone_high": float(self.original_high),
      "refined_entry_zone_low": float(self.low),
      "refined_entry_zone_high": float(self.high),
      "refined_entry_zone_width_pips": float(self.width_pips),
      "structural_invalidation": float(self.stop),
      "original_max_risk_pips": float(self.original_max_risk_pips),
      "refined_max_risk_pips": float(self.refined_max_risk_pips),
      "risk_reduction_pips": float(self.risk_reduction_pips),
    }


def _tick(digits: int) -> Decimal:
  return Decimal(1).scaleb(-int(digits))


def _distance_pips(direction: str, stop: Decimal, price: Decimal, pip: Decimal) -> Decimal:
  return ((price - stop) if direction == "BUY" else (stop - price)) / pip


def refine_entry_zone(
  *,
  direction: str,
  low: Any,
  high: Any,
  invalidation: Any,
  pip_size: Any,
  digits: int,
  settings: EntryRiskSettings,
  maximum_stop_pips: Any = None,
  single_price: bool = False,
) -> RefinedZone:
  """Intersect the technical zone ``[low, high]`` with the prices within the ceiling of ``invalidation``.

  BUY: ``maximum_entry = stop + cap x pip``; the zone's top is cut to it. SELL mirrors (``minimum_entry = stop - cap x pip``, the zone's bottom is raised).
  ``maximum_stop_pips`` is a stricter ceiling the caller already holds (the Go stop envelope's own cap); a wider one never loosens the configured ceiling.

  The refined zone may be narrower than the technical one and never wider; when no price of the technical zone is within the ceiling, or what is left is thinner
  than a configured ``minimum_entry_zone_width_pips`` (0 = off), ``ok`` is False and nothing is manufactured. A one-price entry (a Trendline) is checked, never moved or rounded.
  """
  side = str(direction).upper()
  lo, hi, stop, pip = _d(low), _d(high), _d(invalidation), _d(pip_size)
  cap = settings.cap_pips(maximum_stop_pips)
  minimum_width = Decimal(0) if single_price else settings.minimum_entry_zone_width_pips
  if side not in {"BUY", "SELL"} or pip <= 0 or lo <= 0 or hi < lo or stop <= 0 or digits < 0:
    raise ValueError("invalid risk-zone geometry")
  tick = _tick(digits)
  # The invalidation is the structure's: rounded OUTWARD to the tick (away from price), never toward it.
  stop = stop.quantize(tick, rounding=ROUND_FLOOR if side == "BUY" else ROUND_CEILING)
  if (side == "BUY" and stop >= lo) or (side == "SELL" and stop <= hi):
    return RefinedZone(
      False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, Decimal(0), Decimal(0), (hi - lo) / pip,
      f"the {side} invalidation {stop} is not beyond the technical zone {lo}-{hi}",
    )
  proximal = hi if side == "BUY" else lo
  original_risk = _distance_pips(side, stop, proximal, pip)
  reach = cap * pip
  if single_price:
    if original_risk > cap:
      return RefinedZone(
        False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
        f"the single price {lo} is {original_risk:f} pips from the invalidation, above the {cap:f}-pip ceiling",
      )
    return RefinedZone(True, RISK_UNCHANGED, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0))
  if side == "BUY":
    ceiling = (stop + reach).quantize(tick, rounding=ROUND_FLOOR)
    new_lo = lo.quantize(tick, rounding=ROUND_CEILING)
    new_hi = min(hi.quantize(tick, rounding=ROUND_FLOOR), ceiling)
  else:
    floor_price = (stop - reach).quantize(tick, rounding=ROUND_CEILING)
    new_lo = max(lo.quantize(tick, rounding=ROUND_CEILING), floor_price)
    new_hi = hi.quantize(tick, rounding=ROUND_FLOOR)
  unchanged = original_risk <= cap
  if unchanged:
    # Already inside the ceiling: the zone is exactly what Go published (on the tick), nothing is cut.
    new_lo, new_hi = lo, hi
  if new_hi < new_lo:
    return RefinedZone(
      False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
      f"no price of the technical zone {lo}-{hi} is within {cap:f} pips of the invalidation {stop}",
    )
  width = (new_hi - new_lo) / pip
  refined_risk = _distance_pips(side, stop, new_hi if side == "BUY" else new_lo, pip)
  if width < minimum_width:
    return RefinedZone(
      False, RISK_BELOW_MINIMUM_WIDTH, new_lo, new_hi, stop, lo, hi, original_risk, refined_risk, width,
      f"the part of the zone within {cap:f} pips of the invalidation is {width:f} pips, below the {minimum_width:f}-pip minimum; the zone is not widened",
    )
  return RefinedZone(True, RISK_UNCHANGED if unchanged else RISK_REFINED, new_lo, new_hi, stop, lo, hi, original_risk, refined_risk, width)


@dataclass(frozen=True)
class LegRisk:
  index: int
  price: Decimal
  stop_pips: Decimal


def leg_risks(*, direction: str, stop: Any, prices: Iterable[Any], pip_size: Any) -> list[LegRisk]:
  """Each executable price's distance to the stop in pips (negative or zero: the price is not on the protected side of the stop)."""
  side = str(direction).upper()
  stop_d, pip = _d(stop), _d(pip_size)
  if side not in {"BUY", "SELL"} or stop_d <= 0 or pip <= 0:
    raise ValueError("missing or invalid execution geometry")
  return [LegRisk(i, _d(price), _distance_pips(side, stop_d, _d(price), pip)) for i, price in enumerate(prices)]


def first_leg_violation(*, direction: str, stop: Any, prices: Sequence[Any], pip_size: Any, cap_pips: Any) -> LegRisk | None:
  """The first leg on the wrong side of the stop or further from it than the ceiling, or None when every leg is within the ceiling."""
  if not prices:
    raise ValueError("missing or invalid execution geometry")
  cap = _d(cap_pips)
  for leg in leg_risks(direction=direction, stop=stop, prices=prices, pip_size=pip_size):
    if leg.stop_pips <= 0 or leg.stop_pips > cap:
      return leg
  return None


def validate_prices(*, direction: str, stop: Any, prices: Sequence[Any], pip_size: Any, cap_pips: Any) -> None:
  """Raise ``ValueError`` naming the offending leg. Every price is judged on its own, never on the volume-weighted average."""
  bad = first_leg_violation(direction=direction, stop=stop, prices=prices, pip_size=pip_size, cap_pips=cap_pips)
  if bad is not None:
    raise ValueError(f"entry {bad.price} has invalid stop distance {bad.stop_pips:f} pips (leg {bad.index + 1}, ceiling {_d(cap_pips):f})")


def adverse_slippage_headroom_ticks(*, direction: str, stop: Any, prices: Sequence[Any], pip_size: Any, digits: int, cap_pips: Any) -> int:
  """Ticks of adverse fill the ceiling leaves above the planned legs: the permitted slippage of a market leg.

  The executor refuses a market leg whose live quote is more than ``max_slippage_ticks`` past the leg's declared price, so declaring this headroom turns that
  existing check into the pre-submission revalidation of the ceiling. A leg planned at exactly the ceiling gets 0: no adverse movement is permitted.
  Broker fills can still gap through a price; a planned distance is not a guarantee of the realised loss.
  """
  tick = _tick(digits)
  worst = max(leg.stop_pips for leg in leg_risks(direction=direction, stop=stop, prices=prices, pip_size=pip_size))
  headroom = (_d(cap_pips) - worst) * _d(pip_size) / tick
  return max(0, int(headroom.to_integral_value(rounding=ROUND_FLOOR)))


def max_stop_distance(cap_pips: Any, pip_size: Any) -> Decimal:
  """The ceiling as a price distance (the plan's ``entry.max_stop_distance``)."""
  return _d(cap_pips) * _d(pip_size)


def is_xau(symbol: Any) -> bool:
  return str(symbol).upper() in {"XAU", "XAUUSD"}
