"""RC-1 / SL60: the Algo Bot's fixed execution stop of a standard XAU plan and the entry geometry that serves it.

Analysis Engine publishes technically valid opportunities: a structural invalidation ``S`` (structure plus the strategy's noise buffer, never moved toward price) and
the structure's level ``L`` (the edge the thesis says holds). The Algo Bot owns execution. Owner rule (17 Dec 2026, PR-SL60): every standard (non-scalp) XAU Auto
Algo trade has a stop of exactly ``fixed_stop_pips`` (60) from its shallow leg, and when structure needs a wider stop the ENTRY moves to fit it; the stop is never
compressed and the setup is not refused for being wide.

* a. Go's zone shallow edge is within the fixed stop of ``S``: the zone is Go's own and the stop is moved OUT (never in) to exactly ``fixed_stop_pips`` from the shallow
  leg (``protective_stop.plan_go_invalidation_stop``, as RC-1 did at 50).
* b. the shallow edge is farther: the entry is recalculated. The ladder rests at ``S + leg_offsets_pips`` (60 / 50 / 40 pips, the risk leg 15 from the stop), even when
  that lies deeper than Go's zone; price must travel further into the structure to fill, which is a better price.
* c. quality guard: the first leg would sit on the wrong side of ``L`` (the noise buffer ``S`` to ``L`` alone is wider than the fixed stop): refused
  ``noise_exceeds_fixed_stop``. Entering beyond the level the thesis needs to hold is not the setup.
  PR-SL60b: case b is limited. ``case_b_max_shift_pips`` refuses ``case_b_shift_too_far`` when E1 lies farther than that from Go's zone shallow edge, and
  ``max_entry_distance_atr`` refuses ``entry_too_far_from_price`` when E1 rests farther than that many ATRs behind the executable quote at publish.
* d. the first leg is already behind price at publish: the route's own handling applies unchanged (a market fill inside the ladder, or ``price_through_entry``).

Everything is exact Decimal arithmetic (a 60.000000000001-pip float is not a 60-pip stop). The stop is rounded OUTWARD (away from price) to the broker's tick, so a
rounding can never make a trade riskier than the fixed stop allows. A one-price Trendline has a price of its own that cannot be recalculated: it is checked against the
fixed stop and never moved.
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
# The fixed stop is exceeded by the geometry itself (a final check found a leg past it at a stage that has no better name).
RISK_CAP_EXCEEDED = "xau_execution_stop_cap_exceeded"
# SL60 case c: the noise buffer between the structural level and the structural invalidation is itself wider than the fixed stop.
NOISE_EXCEEDS_FIXED_STOP = "noise_exceeds_fixed_stop"
# PR-Q2b: ``execution.entry_risk.case_a: refuse`` refuses a case-a setup (the zone's shallow edge within the fixed stop of S) instead of trading Go's zone.
CASE_A_REFUSED = "case_a_refused"
# PR-SL60b: ``case_b_max_shift_pips`` refuses a case-b plan whose recalculated first leg E1 lies farther than that from Go's zone shallow edge: the ladder would rest far from
# price and wait for an hour. ``max_entry_distance_atr`` refuses a case-b plan whose E1 is farther than that many ATRs from the executable quote at publish.
CASE_B_SHIFT_TOO_FAR = "case_b_shift_too_far"
ENTRY_TOO_FAR_FROM_PRICE = "entry_too_far_from_price"

# Rejection codes the planner and the worker treat as a refusal of THIS plan (never a crash).
RISK_REJECTION_CODES = frozenset({
  RISK_ZONE_UNAVAILABLE,
  RISK_BELOW_MINIMUM_WIDTH,
  RISK_LADDER_UNAVAILABLE,
  RISK_EXCEEDED_AFTER_ROUNDING,
  RISK_EXCEEDED_AT_SUBMISSION,
  RISK_CAP_EXCEEDED,
  NOISE_EXCEEDS_FIXED_STOP,
  CASE_A_REFUSED,
  CASE_B_SHIFT_TOO_FAR,
  ENTRY_TOO_FAR_FROM_PRICE,
})

# SL60 geometry cases (the ``sl60_geometry{case=...}`` counter and the plan's measured ``sl60_case``).
CASE_ZONE_WITHIN_STOP = "a"
CASE_ENTRY_RECALCULATED = "b"
CASE_NOISE_EXCEEDS = "c"
CASE_ALREADY_THROUGH = "d"

MODE_ENFORCE = "enforce"
MODE_OFF = "off"
_MODES = (MODE_ENFORCE, MODE_OFF)
_KNOWN_KEYS = frozenset({
  "mode", "fixed_stop_pips", "leg_offsets_pips", "risk_leg_offset_pips", "allow_entry_beyond_zone", "minimum_entry_zone_width_pips",
  "preserve_structural_invalidation", "enforce_per_leg", "enforce_before_submission", "allow_entry_zone_expansion", "case_a",
  "case_b_max_shift_pips", "max_entry_distance_atr", "forming_card_max_distance_atr",
})
_CASE_A = ("trade", "refuse")
_DEFAULT_OFFSETS = (Decimal("60"), Decimal("50"), Decimal("40"))


class EntryRiskConfigError(ValueError):
  """``execution.entry_risk`` is invalid. It fails loading (or the plan), never a silent fallback to a default stop."""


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
  always false (a zone is never stretched to manufacture a valid one; case b moves the ENTRY, not the zone): the configuration refuses the other value rather
  than ignoring it. ``fixed_stop_pips`` is a whole number of pips and ``leg_offsets_pips`` are the distances of the ladder legs from the stop, shallowest first.
  """

  mode: str = MODE_OFF
  fixed_stop_pips: Decimal = Decimal("60")
  leg_offsets_pips: tuple[Decimal, ...] = _DEFAULT_OFFSETS
  risk_leg_offset_pips: Decimal = Decimal("15")
  allow_entry_beyond_zone: bool = True
  minimum_entry_zone_width_pips: Decimal = Decimal("0")
  enforce_before_submission: bool = True
  case_a: str = "trade"
  # PR-SL60b, all three off (None) unless the pack sets them. Case b: the most the recalculated E1 may lie from Go's zone shallow edge, in pips.
  case_b_max_shift_pips: Decimal | None = None
  # Case b: the most E1 may lie from the executable quote at publish, in ATRs of the setup's own timeframe (``technical_context.atr``).
  max_entry_distance_atr: Decimal | None = None
  # The Telegram root card of a plan whose first leg is farther than this many ATRs from the quote is not sent until the order activates (the fill recovers it).
  forming_card_max_distance_atr: Decimal | None = None

  @property
  def geometry_variant(self) -> str:
    """The plan snapshot's ``geometry_variant``: g2 when case a is refused, else v0 (the geometry of PR-SL60)."""
    return "g2" if self.case_a == "refuse" else "v0"

  @property
  def enforced(self) -> bool:
    return self.mode == MODE_ENFORCE

  @property
  def cap_pips(self) -> Decimal:
    """The stop distance every executable leg is held to (the shallow leg sits exactly this far from the stop)."""
    return self.fixed_stop_pips


def parse_entry_risk(section: Any) -> EntryRiskSettings:
  """Validate an ``entry_risk`` mapping (or ConfigNode). ``None`` is the default (mode off)."""
  if section is None:
    return EntryRiskSettings()
  if hasattr(section, "to_dict") and not isinstance(section, Mapping):
    section = section.to_dict()
  elif not isinstance(section, Mapping):
    section = {key: getattr(section, key) for key in _KNOWN_KEYS | {"maximum_stop_pips"} if hasattr(section, key)}
  if "maximum_stop_pips" in section:
    raise EntryRiskConfigError("execution.entry_risk.maximum_stop_pips was replaced by fixed_stop_pips (PR-SL60): the stop is exactly that far from the shallow leg")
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

  def decimal(key: str, raw: Any, *, positive: bool) -> Decimal:
    if isinstance(raw, bool):
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be a number, got {raw!r}")
    try:
      value = _d(raw)
    except (ValueError, ArithmeticError):
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be a number, got {raw!r}") from None
    if (positive and value <= 0) or value < 0:
      raise EntryRiskConfigError(f"execution.entry_risk.{key} must be {'> 0' if positive else '>= 0'}, got {raw!r}")
    return value

  def number(key: str, default: str, *, positive: bool) -> Decimal:
    return decimal(key, section.get(key, default), positive=positive)

  if not flag("preserve_structural_invalidation", True):
    raise EntryRiskConfigError("execution.entry_risk.preserve_structural_invalidation must be true: the structural stop is never tightened to meet the fixed stop")
  if not flag("enforce_per_leg", True):
    raise EntryRiskConfigError("execution.entry_risk.enforce_per_leg must be true: the fixed stop applies to every executable leg, not to an average")
  if flag("allow_entry_zone_expansion", False):
    raise EntryRiskConfigError("execution.entry_risk.allow_entry_zone_expansion must be false: a zone is never stretched to manufacture a valid one")
  fixed = number("fixed_stop_pips", "60", positive=True)
  if fixed != fixed.to_integral_value():
    raise EntryRiskConfigError(f"execution.entry_risk.fixed_stop_pips must be a whole number of pips, got {section.get('fixed_stop_pips')!r}")
  raw_offsets = section.get("leg_offsets_pips", [fixed, fixed - 10, fixed - 20] if "fixed_stop_pips" in section else list(_DEFAULT_OFFSETS))
  if isinstance(raw_offsets, (str, bytes)) or not hasattr(raw_offsets, "__iter__"):
    raise EntryRiskConfigError(f"execution.entry_risk.leg_offsets_pips must be a list of pips from the stop, got {raw_offsets!r}")
  offsets = tuple(decimal("leg_offsets_pips", raw, positive=True) for raw in raw_offsets)
  if not offsets:
    raise EntryRiskConfigError("execution.entry_risk.leg_offsets_pips must not be empty")
  if offsets[0] != fixed:
    raise EntryRiskConfigError(f"execution.entry_risk.leg_offsets_pips[0] ({offsets[0]:f}) must equal fixed_stop_pips ({fixed:f}): the shallow leg is exactly the fixed stop from the stop")
  if any(later >= earlier for earlier, later in zip(offsets, offsets[1:])):
    raise EntryRiskConfigError(f"execution.entry_risk.leg_offsets_pips must be strictly decreasing, got {[format(v, 'f') for v in offsets]}")
  case_a = section.get("case_a", "trade")
  if case_a not in _CASE_A:
    raise EntryRiskConfigError(f"execution.entry_risk.case_a must be one of {list(_CASE_A)}, got {case_a!r}")
  def optional(key: str) -> Decimal | None:
    return None if section.get(key) is None else decimal(key, section[key], positive=True)

  risk_leg = number("risk_leg_offset_pips", "15", positive=True)
  if risk_leg >= offsets[-1]:
    raise EntryRiskConfigError(f"execution.entry_risk.risk_leg_offset_pips ({risk_leg:f}) must be below the deepest leg offset ({offsets[-1]:f})")
  return EntryRiskSettings(
    mode=mode,
    fixed_stop_pips=fixed,
    leg_offsets_pips=offsets,
    risk_leg_offset_pips=risk_leg,
    allow_entry_beyond_zone=flag("allow_entry_beyond_zone", True),
    minimum_entry_zone_width_pips=number("minimum_entry_zone_width_pips", "0", positive=False),
    enforce_before_submission=flag("enforce_before_submission", True),
    case_a=case_a,
    case_b_max_shift_pips=optional("case_b_max_shift_pips"),
    max_entry_distance_atr=optional("max_entry_distance_atr"),
    forming_card_max_distance_atr=optional("forming_card_max_distance_atr"),
  )


def entry_risk_settings(cfg: Any | None) -> EntryRiskSettings:
  """The settings of an instrument context (``execution.entry_risk``, with the instrument pack's override merged in)."""
  return parse_entry_risk(getattr(getattr(cfg, "execution", None), "entry_risk", None))


def validate_entry_risk_geometry(settings: EntryRiskSettings, *, ladder_spacing_pips: Any, risk_leg_pips: Any = None) -> None:
  """An enforced ``entry_risk`` must describe the ladder the route really lays: three legs, one ladder step apart (``execution.xau_ladder.min_leg_spacing_pips``), and the
  risk leg where ``execution.reaction_risk_leg.pips_from_stop`` already rests it. A mismatch is a configuration error at load, never a plan that refuses itself at publish."""
  if not settings.enforced:
    return
  offsets = settings.leg_offsets_pips
  step = _d(ladder_spacing_pips)
  if len(offsets) != 3:
    raise EntryRiskConfigError(f"execution.entry_risk.leg_offsets_pips must declare the three-leg XAU ladder, got {len(offsets)} legs")
  gaps = {earlier - later for earlier, later in zip(offsets, offsets[1:])}
  if gaps != {step}:
    raise EntryRiskConfigError(
      f"execution.entry_risk.leg_offsets_pips {[format(v, 'f') for v in offsets]} must be one ladder step ({step:f} pips, execution.xau_ladder.min_leg_spacing_pips) apart",
    )
  if risk_leg_pips is not None and _d(risk_leg_pips) != settings.risk_leg_offset_pips:
    raise EntryRiskConfigError(
      f"execution.entry_risk.risk_leg_offset_pips ({settings.risk_leg_offset_pips:f}) must equal execution.reaction_risk_leg.pips_from_stop ({_d(risk_leg_pips):f}): one risk leg, one distance",
    )


@dataclass(frozen=True)
class RefinedZone:
  """The outcome of fitting one entry to the fixed stop. ``ok`` False means no executable entry (``reason`` says why).

  ``low``/``high`` are the executable zone the route lays the ladder in: Go's own zone in case a, the span of the recalculated ladder (deepest to shallowest leg) in
  case b. ``stop`` is the structural invalidation ``S`` rounded outward. ``case`` is the SL60 case (a, b or c; d is decided later by the route against the live quote).
  """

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
  case: str = ""
  level: Decimal | None = None
  noise_buffer_pips: Decimal = Decimal(0)
  entry_shift_beyond_zone_pips: Decimal = Decimal(0)
  fixed_stop_pips: Decimal = Decimal(0)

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
      "sl60_case": self.case,
      "structural_stop_price": float(self.stop),
      "level_price": None if self.level is None else float(self.level),
      "noise_buffer_pips": float(self.noise_buffer_pips),
      "entry_shift_beyond_zone_pips": float(self.entry_shift_beyond_zone_pips),
      "fixed_stop_pips": float(self.fixed_stop_pips),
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
  level: Any = None,
  single_price: bool = False,
) -> RefinedZone:
  """Fit Go's entry zone ``[low, high]`` to the fixed stop of the structural invalidation ``S`` (``invalidation``) and the structure's level ``L`` (``level``).

  BUY is written; SELL mirrors it. ``Z1`` is the zone's shallow (price-side) edge and ``fixed`` is ``settings.fixed_stop_pips``.

  * a. ``Z1 - S <= fixed``: the zone is Go's, exactly (no rounding of it); the stop is moved out to ``Z1 - fixed`` by the stop planner, never in.
  * b. ``Z1 - S > fixed``: the ladder is recalculated at ``S + leg_offsets_pips`` (the shallow leg ``S + fixed``), even when that is deeper than the zone; the executable
    zone is the span of those legs. With ``allow_entry_beyond_zone`` false this case is refused ``risk_capped_entry_zone_unavailable``.
  * c. (inside b) the shallow leg ``S + fixed`` is below ``L``: ``noise_exceeds_fixed_stop``. ``L`` falls back to the zone's far edge when the caller has none.

  A one-price entry (a Trendline) is checked against the fixed stop and never moved or rounded: farther than the fixed stop, it is ``risk_capped_entry_zone_unavailable``.
  """
  side = str(direction).upper()
  lo, hi, stop, pip = _d(low), _d(high), _d(invalidation), _d(pip_size)
  fixed = settings.fixed_stop_pips
  minimum_width = Decimal(0) if single_price else settings.minimum_entry_zone_width_pips
  if side not in {"BUY", "SELL"} or pip <= 0 or lo <= 0 or hi < lo or stop <= 0 or digits < 0:
    raise ValueError("invalid risk-zone geometry")
  tick = _tick(digits)
  # The invalidation is the structure's: rounded OUTWARD to the tick (away from price), never toward it.
  stop = stop.quantize(tick, rounding=ROUND_FLOOR if side == "BUY" else ROUND_CEILING)
  if (side == "BUY" and stop >= lo) or (side == "SELL" and stop <= hi):
    return RefinedZone(
      False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, Decimal(0), Decimal(0), (hi - lo) / pip,
      f"the {side} invalidation {stop} is not beyond the technical zone {lo}-{hi}", fixed_stop_pips=fixed,
    )
  proximal = hi if side == "BUY" else lo
  far_edge = lo if side == "BUY" else hi
  original_risk = _distance_pips(side, stop, proximal, pip)
  level_price = far_edge if level is None else _d(level)
  buffer_pips = abs(level_price - stop) / pip
  if single_price:
    if original_risk > fixed:
      return RefinedZone(
        False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
        f"the single price {lo} is {original_risk:f} pips from the invalidation, above the {fixed:f}-pip fixed stop", CASE_ENTRY_RECALCULATED, level_price, buffer_pips,
        Decimal(0), fixed,
      )
    return RefinedZone(True, RISK_UNCHANGED, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0), "", CASE_ZONE_WITHIN_STOP, level_price, buffer_pips, Decimal(0), fixed)
  if original_risk <= fixed and settings.case_a == "refuse":
    return RefinedZone(
      False, CASE_A_REFUSED, lo, hi, stop, lo, hi, original_risk, original_risk, (hi - lo) / pip,
      f"the zone shallow edge {proximal} is {original_risk:f} pips from the invalidation, within the {fixed:f}-pip fixed stop: case a is refused (execution.entry_risk.case_a)",
      CASE_ZONE_WITHIN_STOP, level_price, buffer_pips, Decimal(0), fixed,
    )
  if original_risk <= fixed:
    # Case a: already within the fixed stop. The zone is exactly what Go published (on the tick), nothing is cut; the stop planner moves the stop out to the fixed distance.
    width = (hi - lo) / pip
    if width < minimum_width:
      return RefinedZone(
        False, RISK_BELOW_MINIMUM_WIDTH, lo, hi, stop, lo, hi, original_risk, original_risk, width,
        f"the zone is {width:f} pips, below the {minimum_width:f}-pip minimum; the zone is not widened", CASE_ZONE_WITHIN_STOP, level_price, buffer_pips, Decimal(0), fixed,
      )
    return RefinedZone(True, RISK_UNCHANGED, lo, hi, stop, lo, hi, original_risk, original_risk, width, "", CASE_ZONE_WITHIN_STOP, level_price, buffer_pips, Decimal(0), fixed)
  if not settings.allow_entry_beyond_zone:
    return RefinedZone(
      False, RISK_ZONE_UNAVAILABLE, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
      f"the zone shallow edge {proximal} is {original_risk:f} pips from the invalidation, above the {fixed:f}-pip fixed stop, and allow_entry_beyond_zone is false",
      CASE_ENTRY_RECALCULATED, level_price, buffer_pips, Decimal(0), fixed,
    )
  reach = settings.leg_offsets_pips[0] * pip
  deepest = settings.leg_offsets_pips[-1] * pip
  if side == "BUY":
    shallow_leg = (stop + reach).quantize(tick, rounding=ROUND_FLOOR)
    deepest_leg = (stop + deepest).quantize(tick, rounding=ROUND_CEILING)
    new_lo, new_hi = deepest_leg, shallow_leg
    wrong_side = shallow_leg < level_price
  else:
    shallow_leg = (stop - reach).quantize(tick, rounding=ROUND_CEILING)
    deepest_leg = (stop - deepest).quantize(tick, rounding=ROUND_FLOOR)
    new_lo, new_hi = shallow_leg, deepest_leg
    wrong_side = shallow_leg > level_price
  shift = abs(proximal - shallow_leg) / pip
  if wrong_side:
    return RefinedZone(
      False, NOISE_EXCEEDS_FIXED_STOP, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
      f"the noise buffer is {buffer_pips:f} pips (level {level_price}, structural invalidation {stop}), wider than the {fixed:f}-pip fixed stop: a {fixed:f}-pip entry "
      f"{shallow_leg} would sit beyond the level the thesis needs to hold", CASE_NOISE_EXCEEDS, level_price, buffer_pips, shift, fixed,
    )
  limit = settings.case_b_max_shift_pips
  if limit is not None and shift > limit:
    return RefinedZone(
      False, CASE_B_SHIFT_TOO_FAR, lo, hi, stop, lo, hi, original_risk, original_risk, Decimal(0),
      f"the recalculated first leg {shallow_leg} is {shift:f} pips from Go's zone shallow edge {proximal} (zone {lo}-{hi}, structural invalidation {stop}), beyond the "
      f"{limit:f}-pip limit (execution.entry_risk.case_b_max_shift_pips)", CASE_ENTRY_RECALCULATED, level_price, buffer_pips, shift, fixed,
    )
  refined_risk = _distance_pips(side, stop, new_hi if side == "BUY" else new_lo, pip)
  return RefinedZone(
    True, RISK_REFINED, new_lo, new_hi, stop, lo, hi, original_risk, refined_risk, (new_hi - new_lo) / pip, "", CASE_ENTRY_RECALCULATED, level_price, buffer_pips, shift, fixed,
  )


def entry_distance_atr(*, direction: str, first_leg: Any, quote: Any, atr: Any, pip_size: Any) -> Decimal | None:
  """How far the first leg ``first_leg`` rests BEHIND the executable ``quote`` (the price has to come back to it), in ATRs of the setup's own timeframe. 0 when the quote is
  already at or through the leg (case d: the route's own handling applies), ``None`` when the ATR is not usable (the caller then does not judge: it never guesses)."""
  side = str(direction).upper()
  leg, price, atr_d, pip = _d(first_leg), _d(quote), _d(atr), _d(pip_size)
  if side not in {"BUY", "SELL"} or atr_d <= 0 or pip <= 0:
    return None
  distance = (price - leg) if side == "BUY" else (leg - price)
  return max(Decimal(0), distance) / atr_d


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


def structure_level_price(match: Any, direction: str) -> float | None:
  """L: the structural level the thesis says holds, taken from the opportunity.

  The far edge (away from price) of the structure block Go published with the opportunity (``structure.low`` for a BUY, ``structure.high`` for a SELL): the zone's far edge for
  Supply, Demand, Order Block, FVG, iFVG, Confluence Zone, Flip Zone and the CRT anchor, the retest band of Break & Retest, the level band of Key Level, the retracement of
  Shock Retest. A strategy that publishes no structure block (Round Number, Asia Range) falls back to the far edge of Go's entry zone. None when neither exists.
  """
  side = str(direction).upper()
  if side == "BUY":
    value = getattr(match, "structure_low", None)
    if value is None:
      value = getattr(match, "entry_low", None)
  elif side == "SELL":
    value = getattr(match, "structure_high", None)
    if value is None:
      value = getattr(match, "entry_high", None)
  else:
    return None
  return None if value is None else float(value)


def is_xau(symbol: Any) -> bool:
  return str(symbol).upper() in {"XAU", "XAUUSD"}
