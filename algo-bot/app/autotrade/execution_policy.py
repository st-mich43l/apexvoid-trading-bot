"""Setup-aware execution policy, quality tiers, and strategy families."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal, ROUND_HALF_UP
import logging
import math
import time
from types import SimpleNamespace
from typing import Any, Callable

from app.analysis_client.provenance import (
  CATALOG_TAG,
  GO_ORIGIN_TAG,
  REACTION_EXTREME_EVIDENCE,
  STOP_BUDGET_FLOOR_EVIDENCE,
  STOP_BUDGET_STRUCTURAL_EVIDENCE,
)
from app.autotrade.go_containment import STRUCTURE_TIMEFRAME_TAG
from app.autotrade.execution_route import SCALP_MICRO_CLIPS, ExecutionRoutePlan, resolve_execution_route_plan, resolve_single_price_route
from app.autotrade.xau_ladder import LADDER_RATIOS, LADDER_UNAVAILABLE, XAU_DIGITS, ladder_settings, round_price as round_xau_price
from app.autotrade.protective_stop import (
  FinalProtectiveStopPlan,
  ProtectiveStopError,
  approximate_structural_stop_price,
  opposing_zone_context_from_values,
  opposing_zone_context_measured,
  plan_group_protective_stop,
  plan_go_invalidation_stop,
  plan_protective_stop,
  plan_scalp_invalidation_stop,
  primary_tp_pips_from_match,
  scalp_stop_limits,
  stop_bounds_for_reaction_room,
  stop_bounds_from_go_envelope,
)
from app.autotrade.risk_capped_entry import (
  CASE_A_STOP_UNAVAILABLE, CASE_ALREADY_THROUGH, NOISE_EXCEEDS_FIXED_STOP, RISK_CAP_EXCEEDED, RISK_EXCEEDED_AFTER_ROUNDING, RISK_LADDER_UNAVAILABLE, RISK_WAITING_RETEST, RISK_ZONE_UNAVAILABLE, RefinedZone,
  entry_risk_settings, first_leg_violation,
  leg_risks, refine_entry_zone, structure_level_price,
)
from app.autotrade.strategy_match import is_single_price_match
from app.autotrade.strategy_taxonomy import (
  is_m1_scalp_strategy,
  is_xau_retest_ladder_strategy,
  is_reaction_strategy,
  is_scalp_strategy,
  is_technique_or_confluence,
  is_zone_strategy,
  match_bypasses_opposing_structure,
)

log = logging.getLogger(__name__)

# A scalp never targets past this many R (M1 scalps: scalp_rr; range scalps: the
# fixed_rr ladder trimmed to it).
SCALP_MAX_TARGET_R = 2.0

GUARD_MODE_OBSERVE = "observe"
GUARD_MODE_BALANCED = "balanced"
GUARD_MODE_STRICT = "strict"
_GUARD_MODES = (GUARD_MODE_OBSERVE, GUARD_MODE_BALANCED, GUARD_MODE_STRICT)

def _default_runtime_cfg() -> Any:
  from app.core.config import runtime_config
  return runtime_config


def _instrument_context(symbol: str, cfg: Any) -> Any:
  resolver = getattr(cfg, "for_instrument", None)
  if symbol and callable(resolver):
    # Configuration has already been validated at startup. Do not silently
    # fall back to root/XAU policy if a live instrument cannot be resolved.
    return resolver(symbol)
  if symbol and hasattr(cfg, "instruments"):
    from app.runtime.instruments import for_instrument

    return for_instrument(cfg, symbol)
  if hasattr(cfg, "units") and hasattr(cfg, "execution"):
    return cfg
  # Native root YAML keeps execution policy under ``auto_algo`` while a
  # symbol-less unit-test/configured policy evaluation still needs the shared
  # strategy, actionability and risk branches.  Present that one native tree
  # as a narrow execution context; do not reintroduce a flat config model.
  if not symbol and hasattr(cfg, "auto_algo"):
    auto_algo = cfg.auto_algo
    return SimpleNamespace(
      execution=cfg.execution,
      strategies=auto_algo.strategies,
      actionability=auto_algo.actionability,
      risk=auto_algo.risk,
    )
  return cfg


def _instrument_digits(symbol: str, cfg: Any) -> int:
  context = _instrument_context(symbol, cfg)
  units = getattr(context, "units", None)
  if units is not None:
    return int(units.price_digits)
  # A policy unit-test or a caller evaluating a symbol-less match may pass a
  # small execution config rather than an instrument view.  Native YAML has
  # no root ``contract.instrument`` object; use the explicitly resolved
  # instrument when available and retain the broker-safe two-decimal default
  # for symbol-less policy evaluation.
  contract = getattr(context, "contract", None)
  instrument = getattr(contract, "instrument", None)
  return int(getattr(instrument, "price_digits", 2) or 2)


def _planned_entry_price(symbol: str, value: float) -> float:
  """Canonicalize only XAU entry prices with the Manual Algo decimal rule.

  FX entry values intentionally keep the existing route precision. XAU's
  shallow/deep broker prices must use the same Decimal/AwayFromZero rounding
  as Manual Algo, so a Telegram plan and the submitted ladder cannot drift.
  """
  if str(symbol).upper() in {"XAU", "XAUUSD"}:
    return round_xau_price(float(value), digits=XAU_DIGITS)
  return round(float(value), 6)


def _instrument_fixed_targeting(
  symbol: str,
  cfg: Any,
  *,
  strategy: str | None = None,
) -> Any | None:
  """Technique fixed_rr targeting only — M1 scalp strategies stay on scalp book."""
  from app.core.instrument_geometry import technique_fixed_rr_targeting
  from app.autotrade.strategy_taxonomy import is_m1_scalp_strategy

  if strategy and is_m1_scalp_strategy(strategy):
    return None
  # Prefer the already-resolved instrument context when symbol is empty
  # (evaluate_execution_policy passes instrument_cfg as cfg).
  context = _instrument_context(symbol, cfg)
  targeting = getattr(context, "targeting", None)
  if targeting is None and symbol:
    return technique_fixed_rr_targeting(symbol, strategy, cfg)
  if targeting is None:
    return None
  mode = getattr(targeting.mode, "value", targeting.mode)
  if str(mode) != "fixed_rr":
    return None
  # KL12: the instrument may give one strategy its own exit ladder (execution.targeting_by_strategy); every other strategy keeps ``targeting``.
  scoped = getattr(context, "targeting_for_strategy", None)
  if strategy and callable(scoped):
    override = scoped(strategy)
    if override is not None:
      return override
  return targeting


def _room_reduced_ladder(targeting: Any) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
  """The instrument's shorter exit ladder (``targeting.room_reduced_*``), or None when it declares none."""
  multiples = getattr(targeting, "room_reduced_target_r_multiples", None)
  ratios = getattr(targeting, "room_reduced_close_ratios", None)
  if not multiples or not ratios:
    return None
  return tuple(float(v) for v in multiples), tuple(float(v) for v in ratios)


def room_cap_pips(targeting: Any, target_room: Any, *, scalp: bool) -> float | None:
  """The structural room (pips from the planned entry to the nearest opposing technical barrier) that bounds a non-scalp plan's exit ladder, or None.

  Only an instrument that declares a reduced ladder is affected, and only when an opposing barrier stands in front of the entry: with no barrier the full ladder stands.
  """
  if scalp or _room_reduced_ladder(targeting) is None:
    return None
  if getattr(target_room, "opposing_entry", None) is None:
    return None
  try:
    room = float((getattr(target_room, "measured", None) or {}).get("room_pips"))
  except (TypeError, ValueError):
    return None
  return room if math.isfinite(room) else None


def _instrument_volume_multiplier(instrument_cfg: Any) -> float:
  """Pack volume scale for autonomous fixed_rr (FX) instruments.

  Reads ``manual.risk_multiplier`` (FX packs stamp ``1.5`` from
  ``manual_algo.sizing.fx_volume_multiplier``). XAU and non-fixed_rr
  contexts stay at ``1.0``. Invalid values fail soft to ``1.0``.
  """
  raw = getattr(
    getattr(instrument_cfg, "manual", None), "risk_multiplier", 1.0,
  )
  try:
    value = float(1.0 if raw is None else raw)
  except (TypeError, ValueError):
    return 1.0
  if not math.isfinite(value) or value <= 0:
    return 1.0
  return value

# Version of the entry-plan contract (`planned_execution_route`,
# `planned_entry_price`, `planned_leg_entry_prices`) shared with the executor.
ENTRY_PLAN_VERSION = 1
# Every XAU zone strategy trades a band of 30 to 50 pips (owner 2026-10-09). ZL-1: the band is the zone the analysis engine published. A zone wider than 50 pips is
# trimmed to its 50 pips nearest the near edge (a real part of the structure, the stop untouched); a zone thinner than 30 is NEVER widened toward the stop (that
# manufactured width, and moved the stop with it): the engine refuses it at publication (entry_zone_below_minimum_width) and this policy refuses it again as a
# second line, for an opportunity published before the rule or by an engine that does not enforce it.
XAU_ZONE_BAND_MIN_PIPS = 30
XAU_ZONE_BAND_MAX_PIPS = 50
ENTRY_ZONE_BELOW_MINIMUM_WIDTH = "entry_zone_below_minimum_width"

ROUTE_MARKET = "market"
ROUTE_SINGLE_LIMIT = "single_limit"
ROUTE_ZONE_SPLIT = "zone_split"
# The policy allows either route: the executor picks deterministically and is
# not held to one planned entry.
ROUTE_EITHER = "either"


def _execution_entry_zone(
  match: Any,
  *,
  instrument_cfg: Any,
  pip_size: float,
  zone_band: bool = False,
) -> tuple[float, float, bool]:
  """Return the policy-owned entry band while preserving raw Go structure.

  ``zone_band``: this XAU zone strategy trades a 30-50 pip band (see
  XAU_ZONE_BAND_*). A wider zone is trimmed to its 50 pips nearest the near edge and reported as changed; a thinner one is never widened.
  """
  raw_low = float(getattr(match, "entry_low", 0.0))
  raw_high = float(getattr(match, "entry_high", 0.0))
  tags = tuple(getattr(match, "tags", ()) or ())
  symbol = str(getattr(match, "symbol", "") or "").upper()
  kind = str(getattr(match, "structural_kind", "") or "").lower()
  if (
    GO_ORIGIN_TAG not in tags
    or symbol not in {"XAU", "XAUUSD"}
    or pip_size <= 0
  ):
    return raw_low, raw_high, False
  if not zone_band or kind in {"fvg", "ifvg", "break_retest"}:
    return raw_low, raw_high, False

  direction = str(getattr(match, "direction", "") or "").upper()
  max_width = XAU_ZONE_BAND_MAX_PIPS * pip_size
  width = raw_high - raw_low
  if width > max_width + 1e-12:
    # Trim the far edge: the band keeps its 50 pips nearest the near edge. The stop is
    # Go's invalidation and is not pulled in - a trimmed band never shrinks the risk.
    if direction == "BUY":
      return raw_high - max_width, raw_high, True
    if direction == "SELL":
      return raw_low, raw_low + max_width, True
  return raw_low, raw_high, False


def entry_zone_minimum_width_pips(instrument_cfg: Any) -> float:
  """The instrument's minimum entry-zone width in pips (0 when it has none or the configuration cannot say)."""
  try:
    return float(getattr(instrument_cfg, "entry_zone_min_width_pips", 0.0) or 0.0)
  except (TypeError, ValueError):
    return 0.0


def _band_extension_pips(
  match: Any, *, low: float, high: float, pip_size: float,
  max_stop_pips: float | None = None,
) -> float:
  """Pips the execution band extends past Go's zone on the stop side.

  With ``max_stop_pips`` the extension is held so the stop, which moves out by the
  same distance, stays inside the stop envelope's cap: the band may grow only as far
  as the envelope leaves room beyond Go's own invalidation distance.
  """
  if pip_size <= 0:
    return 0.0
  direction = str(getattr(match, "direction", "") or "").upper()
  if direction == "BUY":
    extension = float(getattr(match, "entry_low", low)) - low
    shallow_gap = float(getattr(match, "entry_high", high)) - float(
      getattr(match, "go_invalidation_price", 0.0) or 0.0
    )
  elif direction == "SELL":
    extension = high - float(getattr(match, "entry_high", high))
    shallow_gap = float(getattr(match, "go_invalidation_price", 0.0) or 0.0) - float(
      getattr(match, "entry_low", low)
    )
  else:
    return 0.0
  pips = max(0.0, extension / pip_size)
  if max_stop_pips is not None and getattr(match, "go_invalidation_price", None) is not None:
    pips = min(pips, max(0.0, float(max_stop_pips) - shallow_gap / pip_size))
  return pips


OUTCOME_ALLOW = "allow"
OUTCOME_ALLOW_WITH_WARNING = "allow_with_warning"
OUTCOME_ADJUST_TARGET = "adjust_target"
OUTCOME_WAIT = "wait"
OUTCOME_BLOCK = "block"

# Preference / quality signals that must never terminal-reject or consume a
# setup. They stay on the measured payload for ranking and ops telemetry.
# Structural zero-room / entry-inside conflicts are NOT listed here — those
# hard-block via evaluate_structural_target_room + worker.
PREFERENCE_TELEMETRY_REASONS = frozenset({
  "policy_regime_not_permitted",
  "policy_reward_risk_insufficient",
  "policy_confluence_below_minimum",
  "policy_zone_too_wide",
  "policy_target_room_insufficient",
  "tier_c_analysis_only",
  "all_matches_tier_c",
  "insufficient_target_room",
  "zone_width_contract_rejected",
  "zone_too_wide",
  "zone_too_narrow",
  "source_level_exhausted",
  "round_without_structural_anchor",
  "low_confluence_counter_bias_in_range",
  "counter_bias_disabled",
  "counter_bias_target_barrier",
  "target_room_insufficient",
  "context_degraded",
  "contested_corridor",
  "nearby_opposing_structure",
  "htf_veto",
  "opposing_barrier",
  "opposing_ahead",
  "overlap_veto",
  "overlapping_zone_conflict",
  "ambiguous_waiting_confirmation",
  "opposing_zone_ahead",
  "zone_cooldown",
  "m1_trigger_wait",
  "m1_trigger_expired",
  "news_window_active",
  "news_guard_unavailable",
  "rr_pre_gate",
  "opposing_barrier_rr_insufficient",
  # Positive room but ladder prefers more — legacy cap codes kept for
  # historical telemetry / old events:
  "opposing_barrier_target_capped",
  "opposing_barrier_target_capped_below_ladder",
  "configured_ladder_does_not_fit",
  # Opposing barrier present but not binding — the full configured ladder
  # already fits within buffered room; same allow/effective-target outcome
  # as no_opposing_barrier, split out only for telemetry clarity.
  "opposing_barrier_full_ladder_fits",
  # Owner 2026-08-06: barrier room ignored; configured partial ladder kept
  # when usable room is still above the execution-cost floor.
  "opposing_barrier_room_ignored_full_ladder",
  "opposing_barrier_no_configured_targets",
  # Entry falls inside a neutral key-level band (round number / reaction
  # level) rather than a directional supply/demand zone. Unlike genuine
  # zone containment (entry_inside_opposing_zone, still a hard block below),
  # a level has no side and is a weak/ambiguous signal on its own.
  "entry_inside_opposing_level",
  # Entry falls inside a zone whose side couldn't be cleanly classified as
  # opposing this direction (classify_barrier_relationship's
  # "overlapping_neutral"). Same reasoning as entry_inside_opposing_level:
  # only a zone that's unambiguously on the opposing side is the real
  # structural wall entry_inside_opposing_zone hard-blocks for.
  "entry_inside_ambiguous_zone",
})


@dataclass(frozen=True)
class StructuralBarrier:
  """One price structure evaluated by an execution guard.

  ``barrier_id`` is deliberately stable enough to compare with the
  candidate source identity.  The worker may still build a deterministic
  fallback id from geometry for older StrategyMatch payloads.
  """
  barrier_id: str
  source_type: str
  side: str
  low: float
  high: float
  level_kind: str = ""
  timeframe: str = ""
  touches: int = 0
  score: float = 0.0
  is_primary_source: bool = False
  is_supporting_source: bool = False


@dataclass(frozen=True)
class ExecutionGuardDecision:
  """Typed result of a structural-quality guard evaluation. ``hard_block``
  (not ``outcome`` alone) is the single source of truth for whether a
  caller may delete/consume a match or terminal-reject a candidate -
  ``outcome`` is presentation/observability detail.
  """
  guard: str
  outcome: str
  reason_code: str
  message: str
  hard_block: bool
  measured: dict[str, Any] = field(default_factory=dict)
  barrier: StructuralBarrier | None = None


# Compatibility for the first replay commit on this branch.  New code should
# use the explicit public name above.
GuardOutcome = ExecutionGuardDecision


TIER_A = "A"
TIER_B = "B"
TIER_C = "C"

@dataclass(frozen=True)
class ExecutionPolicy:
  strategy: str
  min_confluence: int
  max_entry_drift_atr: float
  max_entry_drift_pips: float
  max_zone_width_atr: float
  min_target_room_atr: float
  min_reward_risk: float
  risk_multiplier: float
  order_type_preference: str  # limit | market | either
  permitted_regimes: tuple[str, ...]
  entry_distribution: str = "either"  # single | zone_split | either


@dataclass(frozen=True)
class ExecutionPolicyEvaluation:
  allowed: bool
  reason_code: str
  message: str
  terminal: bool
  measured: dict[str, Any]
  policy: ExecutionPolicy | None = None


def preference_allow(
  reason_code: str,
  message: str,
  measured: dict[str, Any],
  policy: ExecutionPolicy | None = None,
) -> ExecutionPolicyEvaluation:
  """Record a preference miss without denying publication."""
  payload = {
    **dict(measured),
    "preference_telemetry": True,
    "preference_reason_code": reason_code,
    "preference_message": message,
  }
  return ExecutionPolicyEvaluation(
    True,
    reason_code,
    message,
    False,
    payload,
    policy,
  )


def _profile_for(strategy: str):
  """The strategy's own catalog row; unknown strategies are not admitted."""
  from app.autotrade.strategy_catalog import lookup_profile

  profile = lookup_profile(strategy)
  if profile is None:
    raise ValueError(f"unknown execution strategy: {strategy}")
  return profile


def policy_for(strategy: str, cfg: Any | None = None) -> ExecutionPolicy:
  profile = _profile_for(strategy)
  base = profile.execution
  if cfg is None:
    cfg = _default_runtime_cfg()
  section = base.drift_section
  max_entry_drift_atr = base.max_entry_drift_atr
  if section is not None:
    configured_drift = getattr(cfg.execution, section).max_entry_drift_atr
    if configured_drift is not None:
      max_entry_drift_atr = float(configured_drift)
  min_reward_risk = base.min_reward_risk
  if base.min_rr_from_range_config:
    min_reward_risk = float(
      cfg.execution.range.min_rr
      if cfg.execution.range.min_rr is not None
      else base.min_reward_risk
    )
  return ExecutionPolicy(
    strategy=profile.name,
    min_confluence=base.min_confluence,
    max_entry_drift_atr=max_entry_drift_atr,
    max_entry_drift_pips=base.max_entry_drift_pips,
    max_zone_width_atr=base.max_zone_width_atr,
    min_target_room_atr=base.min_target_room_atr,
    min_reward_risk=min_reward_risk,
    risk_multiplier=base.risk_multiplier,
    order_type_preference=base.order_type_preference,
    permitted_regimes=base.permitted_regimes,
    entry_distribution=base.entry_distribution,
  )


def _catalog_id(match: Any) -> str:
  """The Go catalog id of the strategy (``key_level``), read from the adapter's ``catalog:`` tag; the display name when absent."""
  for tag in tuple(getattr(match, "tags", ()) or ()):
    if isinstance(tag, str) and tag.startswith(CATALOG_TAG):
      return tag[len(CATALOG_TAG):]
  return str(getattr(match, "strategy", "") or "unknown")


def _structure_timeframe(match: Any) -> str:
  """The timeframe the setup's structure was found on (``M15``/``H1`` for a higher-timeframe zone), ``M5`` when the opportunity carries none."""
  for tag in tuple(getattr(match, "tags", ()) or ()):
    if isinstance(tag, str) and tag.startswith(STRUCTURE_TIMEFRAME_TAG):
      return tag[len(STRUCTURE_TIMEFRAME_TAG):].upper() or "M5"
  return "M5"


def _emit_metric(sink: Callable[[str, str, dict[str, str]], None] | None, name: str, symbol: str, dimensions: dict[str, str]) -> None:
  """Counters are telemetry: a failing sink is never a reason to refuse or alter a plan."""
  if sink is None:
    return
  try:
    sink(name, symbol, dict(dimensions))
  except Exception:  # noqa: BLE001 - telemetry must not block admission
    log.exception("execution policy metric failed name=%s symbol=%s", name, symbol)


def _ladder_ratio_profile(*, symbol: str, strategy: str, ratios: Any, settings: Any) -> str:
  """``auto_vc`` when this plan is a non-scalp Auto XAU ladder split by ``execution.xau_ladder.auto_ratios`` (X3), else ``default``."""
  table = settings.auto_ratio_table()
  if not table or symbol.upper() not in {"XAU", "XAUUSD"} or is_scalp_strategy(strategy):
    return "default"
  planned = tuple(round(float(r), 6) for r in (ratios or ()))
  if len(planned) not in table or planned == tuple(round(float(r), 6) for r in LADDER_RATIOS[len(planned)]):
    return "default"
  return "auto_vc" if planned == tuple(round(float(r), 6) for r in table[len(planned)]) else "default"


_STUDY_LADDER_RATIOS = {1: (1.0,), 2: (0.6, 0.4), 3: (0.6, 0.2, 0.2)}


def _geometry_variant(route_plan: ExecutionRoutePlan, *, entry_risk: Any, case: str, direction: str, stop: float, pip: float, quote: float) -> ExecutionRoutePlan | None:
  """PR-Q2b: the route of a risk-capped XAU plan under ``execution.entry_risk.case_a_stop`` / ``ladder``; None when the variant leaves no executable plan.

  g1 (case a keeps the structural stop S): ladder legs not farther from S than the risk leg are dropped; fewer than two left is no ladder.
  g3 / g4: one order at the first / second ladder leg (E1 / E2), a market order when the quote is already through it. The stop stays where the three-leg ladder puts it.
  """
  sign = 1 if direction == "BUY" else -1
  prices = list(route_plan.planned_leg_entry_prices or (route_plan.planned_entry_price,))
  variant = entry_risk.geometry_variant
  if variant == "g1":
    if case != "a":
      return route_plan
    kept = [price for price in prices if sign * (price - stop) / pip > float(entry_risk.risk_leg_offset_pips) + 1e-9]
    if len(kept) < 2 or kept[0] != prices[0]:
      return None
    if len(kept) == len(prices):
      return route_plan
    return replace(route_plan, planned_leg_entry_prices=tuple(kept), planned_leg_volume_ratios=_STUDY_LADDER_RATIOS[len(kept)])
  if variant in {"g3", "g4"}:
    price = prices[1] if variant == "g4" and len(prices) > 1 else prices[0]
    if sign * (quote - price) <= 0:
      return replace(
        route_plan, route=ROUTE_MARKET, planned_entry_price=quote, planned_leg_entry_prices=(quote,), planned_leg_volume_ratios=(), entry_geometry="single",
        routing_reason=f"{variant}: one market order, the quote is already through the {'second' if variant == 'g4' else 'first'} ladder leg", immediate_market=True,
      )
    return replace(
      route_plan, route=ROUTE_SINGLE_LIMIT, planned_entry_price=price, planned_leg_entry_prices=(price,), planned_leg_volume_ratios=(), entry_geometry="single",
      routing_reason=f"{variant}: one limit at the {'second' if variant == 'g4' else 'first'} ladder leg", immediate_market=False,
    )
  return route_plan


def _fixed_distance_stop(*, direction: str, entry: float, stop_pips: float, pip_size: float, digits: int) -> FinalProtectiveStopPlan:
  """PR-Q2: the stop exactly ``stop_pips`` from the fill."""
  quantum = Decimal(1).scaleb(-digits)
  entry_value = Decimal(str(entry)).quantize(quantum, rounding=ROUND_HALF_UP)
  distance = Decimal(str(stop_pips)) * Decimal(str(pip_size))
  stop = (entry_value - distance if direction == "BUY" else entry_value + distance).quantize(quantum, rounding=ROUND_HALF_UP)
  pips = abs(entry_value - stop) / Decimal(str(pip_size))
  return FinalProtectiveStopPlan(
    entry_price=entry_value, base_stop_price=stop, base_stop_pips=pips, final_stop_price=stop, final_stop_distance=abs(entry_value - stop),
    final_stop_pips=pips, raw_stop_price=stop, clamped=False, source="ltf_choch_stop", adjustment="none", adjustment_zone_id=None,
    adjustment_zone_low=None, adjustment_zone_high=None,
  )


def evaluate_execution_policy(
  match: Any,
  *,
  spot_price: float,
  regime: str | None,
  pip_size: float,
  cfg: Any | None = None,
  opposing_zone_low: float | None = None,
  opposing_zone_high: float | None = None,
  opposing_zone_id: str | None = None,
  executable_quote: float | None = None,
  trigger_wick_extreme: float | None = None,
  available_target_room_pips: float | None = None,
  metric_sink: Callable[[str, str, dict[str, str]], None] | None = None,
  now: float | None = None,
) -> ExecutionPolicyEvaluation:
  """Enforce every declared setup policy before candidate publication."""
  if cfg is None:
    cfg = _default_runtime_cfg()
  symbol = str(getattr(match, "symbol", "") or "")
  instrument_cfg = _instrument_context(symbol, cfg)
  execution = instrument_cfg.execution
  try:
    policy = policy_for(
      str(getattr(match, "strategy", "")),
      SimpleNamespace(execution=execution),
    )
  except ValueError as exc:
    return ExecutionPolicyEvaluation(
      False,
      "unknown_strategy_policy",
      str(exc),
      True,
      {},
      None,
    )
  # PR-Q2: a plan whose lower-timeframe CHoCH triggered. One market order with the stop a set distance from it (app.autotrade.confirmed_entry): no
  # zone band, no ladder, no structural stop planning and no RC-1 refit.
  ltf_stop_pips = getattr(match, "confirmed_stop_pips", None)
  ltf_entry = ltf_stop_pips is not None
  retest_ladder = not ltf_entry and symbol.upper() in {"XAU", "XAUUSD"} and is_xau_retest_ladder_strategy(
    policy.strategy
  )
  if retest_ladder:
    # A level retest on gold scales in like the zone strategies: its band is widened
    # to 50 pips (_execution_entry_zone) and laid out as Manual Algo's shallow/deep
    # ladder, with the stop following the band inside the envelope cap.
    policy = replace(
      policy, order_type_preference="limit", entry_distribution="zone_scale",
    )
  atr = float(getattr(match, "atr", 0.0) or 0.0)
  direction = str(getattr(match, "direction", "")).upper()
  go_origin = GO_ORIGIN_TAG in tuple(getattr(match, "tags", ()) or ())
  reaction_anchored = go_origin and REACTION_EXTREME_EVIDENCE in tuple(getattr(match, "reasons", ()) or ())
  # Every Go evaluation counter carries the strategy and the timeframe its structure was found on (M5 unless a higher-timeframe zone).
  reaction_anchored_dims = {"strategy": _catalog_id(match), "timeframe": _structure_timeframe(match)}
  go_reasons = tuple(getattr(match, "reasons", ()) or ()) if go_origin else ()
  stop_budget_metric = (
    "go_stop_budget_structural" if STOP_BUDGET_STRUCTURAL_EVIDENCE in go_reasons
    else "go_stop_budget_floor" if STOP_BUDGET_FLOOR_EVIDENCE in go_reasons
    else None
  )
  pip = pip_size if pip_size > 0 else 0.1
  # TL-LIVE-2: a match that declares the typed one-price execution (Trendline) has no zone: the entry is its projected price, entry_low == entry_high. It is not trimmed,
  # widened or laddered, and the 30-pip XAU minimum does not apply to it (it is not a scalp, and every other rule still does).
  single_price = is_single_price_match(match)
  zone_band_trim = (
    not single_price
    and not ltf_entry
    and symbol.upper() in {"XAU", "XAUUSD"}
    and not is_m1_scalp_strategy(str(getattr(match, "strategy", "") or ""))
    and not is_scalp_strategy(str(getattr(match, "strategy", "") or ""))
    and (policy.entry_distribution == "zone_scale" or retest_ladder)
  )
  low, high, execution_zone_expanded = _execution_entry_zone(
    match,
    instrument_cfg=instrument_cfg,
    pip_size=pip,
    zone_band=zone_band_trim,
  )
  if ltf_entry:
    low, high, execution_zone_expanded = float(match.entry_low), float(match.entry_high), False
  # _execution_entry_zone leaves the FVG / iFVG / break-retest kinds untrimmed; the RC-1 refinement below honours the same rule.
  zone_band_trim = zone_band_trim and str(getattr(match, "structural_kind", "") or "").lower() not in {"fvg", "ifvg", "break_retest"}
  xau_non_scalp = (
    symbol.upper() in {"XAU", "XAUUSD"}
    and not is_m1_scalp_strategy(str(getattr(match, "strategy", "") or ""))
    and not is_scalp_strategy(
      str(getattr(match, "strategy", "") or ""),
      strategy_mode=str(getattr(match, "strategy_mode", "") or ""),
    )
  )
  minimum_zone_pips = entry_zone_minimum_width_pips(instrument_cfg)
  if go_origin and xau_non_scalp and minimum_zone_pips > 0 and not single_price and not ltf_entry:
    # The zone Go published is the zone: its width is measured as published (before any trim) and is never manufactured here.
    published_pips = (
      float(getattr(match, "entry_high", high)) - float(getattr(match, "entry_low", low))
    ) / pip
    if round(published_pips, 3) < minimum_zone_pips:
      return ExecutionPolicyEvaluation(
        False,
        ENTRY_ZONE_BELOW_MINIMUM_WIDTH,
        f"non-scalping XAU entry zone is {published_pips:.1f} pips, below the {minimum_zone_pips:g}-pip minimum; the zone is not widened",
        True,
        {
          "entry_zone_pips": round(published_pips, 3),
          "minimum_entry_zone_pips": minimum_zone_pips,
          "entry_low": float(getattr(match, "entry_low", low)),
          "entry_high": float(getattr(match, "entry_high", high)),
        },
        policy,
      )
  # RC-1 / SL60: the Algo Bot's fixed execution stop (standard XAU: exactly 60 pips from the shallow leg, execution.entry_risk). AE publishes the structural invalidation S and
  # the structure's level L as structure gives them; the entry is fitted to the stop and never the stop to the entry: Go's zone when it is within the fixed stop of S (the
  # stop moves OUT to it), otherwise the ladder recalculated at S + 60/50/40 pips, or refused ``noise_exceeds_fixed_stop`` when the noise buffer S -> L alone is wider.
  entry_risk = entry_risk_settings(instrument_cfg)
  risk_capped = go_origin and xau_non_scalp and entry_risk.enforced and not ltf_entry
  risk_cap_pips: float | None = None
  refined_zone: RefinedZone | None = None
  if risk_capped:
    risk_cap_pips = float(entry_risk.fixed_stop_pips)
    raw_low = float(getattr(match, "entry_low", low))
    raw_high = float(getattr(match, "entry_high", high))
    risk_dims = {"strategy": _catalog_id(match), "timeframe": _structure_timeframe(match)}
    go_invalidation = getattr(match, "go_invalidation_price", None)
    if go_invalidation is None:
      return ExecutionPolicyEvaluation(
        False, RISK_ZONE_UNAVAILABLE, "the opportunity carries no structural invalidation to fit the fixed stop to", True,
        {"original_entry_zone_low": raw_low, "original_entry_zone_high": raw_high, "risk_cap_pips": risk_cap_pips}, policy,
      )
    try:
      refined_zone = refine_entry_zone(
        direction=direction, low=raw_low, high=raw_high, invalidation=go_invalidation, pip_size=pip, digits=_instrument_digits("", instrument_cfg),
        settings=entry_risk, level=structure_level_price(match, direction), single_price=single_price,
      )
    except (ValueError, ArithmeticError, TypeError) as exc:
      return ExecutionPolicyEvaluation(
        False, RISK_ZONE_UNAVAILABLE, str(exc), True,
        {"original_entry_zone_low": raw_low, "original_entry_zone_high": raw_high, "risk_cap_pips": risk_cap_pips}, policy,
      )
    if not refined_zone.ok:
      _emit_metric(metric_sink, "risk_capped_entry_rejected", symbol, {**risk_dims, "reason": refined_zone.reason})
      if refined_zone.reason == NOISE_EXCEEDS_FIXED_STOP:
        # Counted per strategy, with S, L and the buffer in pips in the log: this is the setup the fixed stop cannot hold, not a wide one.
        _emit_metric(metric_sink, "sl60_geometry", symbol, {"strategy": risk_dims["strategy"], "case": refined_zone.case})
        _emit_metric(metric_sink, NOISE_EXCEEDS_FIXED_STOP, symbol, {"strategy": risk_dims["strategy"]})
        log.info(
          "noise_exceeds_fixed_stop strategy=%s direction=%s structural_invalidation=%s level=%s noise_buffer_pips=%s fixed_stop_pips=%s",
          risk_dims["strategy"], direction, refined_zone.stop, refined_zone.level, f"{refined_zone.noise_buffer_pips:f}", f"{refined_zone.fixed_stop_pips:f}",
        )
      return ExecutionPolicyEvaluation(
        False,
        refined_zone.reason,
        refined_zone.detail or "no executable entry within the fixed stop",
        True,
        {**refined_zone.measured(), "risk_cap_pips": risk_cap_pips, "strategy": _catalog_id(match)},
        policy,
      )
    if not single_price:
      low, high = float(refined_zone.low), float(refined_zone.high)
      band_max = XAU_ZONE_BAND_MAX_PIPS * pip
      if zone_band_trim and high - low > band_max + 1e-12:
        low, high = (high - band_max, high) if direction == "BUY" else (low, low + band_max)
      execution_zone_expanded = (low, high) != (raw_low, raw_high)
    _emit_metric(metric_sink, "risk_capped_entry_refined" if refined_zone.changed else "risk_capped_entry_unchanged", symbol, risk_dims)
    _emit_metric(metric_sink, "sl60_geometry", symbol, {"strategy": risk_dims["strategy"], "case": refined_zone.case})
    _emit_metric(metric_sink, "xau_geometry", symbol, {"case": refined_zone.case, "variant": entry_risk.geometry_variant})
  confluence = int(getattr(match, "confluence", 0) or 0)
  # The width gate judges the structure Go found; the XAU retest ladder widens the
  # traded band on purpose, so measure it on Go's own band.
  gate_width = (
    float(getattr(match, "entry_high", high)) - float(getattr(match, "entry_low", low))
    if retest_ladder or (
      execution_zone_expanded
      and str(getattr(match, "structural_kind", "") or "").lower() not in {"fvg", "ifvg"}
    )
    else high - low
  )
  zone_width_atr = (
    gate_width / atr if atr > 0 and math.isfinite(atr) else float("inf")
  )
  targets = tuple(int(value) for value in getattr(match, "targets_pips", ()) or ())
  target_model = str(
    getattr(match, "target_model", "") or (
      "hybrid"
      if getattr(match, "target_price", None) is not None and targets
      else "absolute"
      if getattr(match, "target_price", None) is not None
      else "fill_relative"
    )
  ).strip().lower()
  absolute_target = getattr(match, "absolute_target_price", None)
  if absolute_target is None:
    absolute_target = getattr(match, "target_price", None)
  # Policy is evaluated against the actual planned entry, not the detector
  # tick. A fill-relative ladder is anchored later to the broker fill and
  # therefore must never be converted into a detection-relative price here.
  entry_distribution = (
    policy.entry_distribution
    if policy.entry_distribution != "either"
    else "zone_split"
    if policy.order_type_preference == "limit" and zone_width_atr >= 0.5
    else "single"
  )
  auto_entry_mode = str(
    getattr(getattr(instrument_cfg, "auto_entry", None), "mode", "scale")
    or "scale"
  ).strip().lower()
  single_best_entry = auto_entry_mode == "single_best"
  if single_best_entry:
    entry_distribution = "single"
  quote = float(
    spot_price if executable_quote is None else executable_quote
  )
  digits = _instrument_digits("", instrument_cfg)
  if single_price or ltf_entry:
    entry_distribution = "single"
  manual_xau_ladder = (
    not single_price
    and not ltf_entry
    and symbol.upper() in {"XAU", "XAUUSD"} and not is_m1_scalp_strategy(
      str(getattr(match, "strategy", "") or "")
    )
  )
  zone_scaling = execution.zone_scaling
  execution_entry = execution.entry
  reaction_execution = execution.reaction
  # Pick a risk-aware entry for instruments that use the generic route. XAU's
  # non-scalp ladder deliberately replaces that anchor with Manual Algo's
  # shallow/deep geometry below; its structural stop is still used for the
  # protective-stop contract.
  structural_stop_for_entry: float | None = None
  risk_targeted_entry_pips: float | None = None
  if bool(reaction_execution.risk_targeted_entry_enabled):
    if go_origin and getattr(match, "go_invalidation_price", None) is not None:
      # Go already owns the complete invalidation.  Do not reinterpret it as
      # a swing and add Python's ATR buffer before choosing the entry.
      structural_stop_for_entry = float(match.go_invalidation_price)
      risk_targeted_entry_pips = float(reaction_execution.stop_min_pips)
    structure_swing_value = getattr(match, "structure_swing", None)
    if (
      structural_stop_for_entry is None
      and structure_swing_value is not None
      and atr > 0
    ):
      structural_stop_for_entry = approximate_structural_stop_price(
        direction=direction,
        structure_swing=float(structure_swing_value),
        atr=atr,
        structure_buffer_atr=float(execution.scaling.add.stop_buffer_atr),
      )
      risk_targeted_entry_pips = float(reaction_execution.stop_min_pips)
  route_plan = ExecutionRoutePlan(
    route=ROUTE_MARKET, planned_entry_price=quote, planned_leg_entry_prices=(quote,), entry_geometry="single",
    routing_reason="lower-timeframe CHoCH out of the tapped zone", valid=True, immediate_market=True,
  ) if ltf_entry else resolve_single_price_route(
    direction=direction,
    price=float(match.execution_price),
    executable_quote=quote,
    proximity=float(match.execution_proximity or 0.0),
    valid_until=match.execution_valid_until,
    now=time.time() if now is None else float(now),
    digits=digits,
  ) if single_price else resolve_execution_route_plan(
    direction=direction,
    order_type_preference=policy.order_type_preference,
    entry_distribution=entry_distribution,
    executable_quote=quote,
    zone_low=low,
    zone_high=high,
    atr=atr,
    structural_stop=structural_stop_for_entry,
    target_risk_pips=risk_targeted_entry_pips,
    pip_size=pip,
    zone_fill_enabled=bool(zone_scaling.fill_enabled),
    zone_fill_min_atr=float(zone_scaling.fill_min_atr or 0.5),
    inside_zone_market_entry_enabled=bool(
      execution_entry.inside_zone_market_entry_enabled
    ),
    single_entry_market_inside=single_best_entry,
    zone_fill_fallback_enabled=bool(zone_scaling.fill_fallback_enabled),
    digits=digits,
    allow_either=False,
    scale_first_leg_fraction=float(
      zone_scaling.first_leg_fraction or 0.80
    ),
    scale_step_atr=float(zone_scaling.scale_step_atr or 0.5),
    reaction_scale_enabled=bool(
      instrument_cfg.strategies.reaction.scale_enabled
    ),
    reaction_market_fraction=float(
      reaction_execution.market_fraction or 0.80
    ),
    reaction_scale_fraction=float(
      reaction_execution.scale_fraction or 0.20
    ),
    reaction_scale_step_atr=float(
      reaction_execution.scale_step_atr or 0.5
    ),
    reaction_scale_invalid_policy=str(
      reaction_execution.scale_invalid_policy or "single_market"
    ),
    strategy=str(getattr(match, "strategy", "") or ""),
    entry_clips=int(getattr(
      getattr(instrument_cfg, "targeting", None),
      "entry_clips",
      SCALP_MICRO_CLIPS,
    )),
    manual_xau_ladder=manual_xau_ladder,
    ladder_settings=ladder_settings(instrument_cfg),
  )
  if not route_plan.valid:
    risk_ladder_refused = risk_capped and route_plan.reject_code == LADDER_UNAVAILABLE
    return ExecutionPolicyEvaluation(
      False,
      RISK_LADDER_UNAVAILABLE if risk_ladder_refused else route_plan.reject_code or "execution_route_unresolved",
      route_plan.reject_reason or "execution route could not be resolved",
      True,
      {
        "order_type_preference": policy.order_type_preference,
        "entry_distribution": entry_distribution,
        "routing_reason": route_plan.routing_reason,
        "planned_zone_low": low,
        "planned_zone_high": high,
        "executable_quote": quote,
        **({**refined_zone.measured(), "risk_cap_pips": risk_cap_pips, "risk_capped_entry_reason": RISK_LADDER_UNAVAILABLE, "route_reject_code": route_plan.reject_code} if refined_zone is not None else {}),
      },
      policy,
    )
  # PR-Q2b: the stop is planned from the three-leg ladder the route laid, whatever geometry variant then trades.
  stop_basis_legs = list(route_plan.planned_leg_entry_prices or ())
  stop_basis_ratios = list(route_plan.planned_leg_volume_ratios or ())
  basis_entry_price = route_plan.planned_entry_price
  if risk_capped and refined_zone is not None and not single_price and entry_risk.geometry_variant != "v0":
    varied = _geometry_variant(
      route_plan, entry_risk=entry_risk, case=refined_zone.case, direction=direction, stop=float(refined_zone.stop), pip=pip, quote=float(quote),
    )
    if varied is None:
      return ExecutionPolicyEvaluation(
        False, CASE_A_STOP_UNAVAILABLE, "the structural stop leaves fewer than two ladder legs farther from it than the risk leg", True,
        {**refined_zone.measured(), "risk_cap_pips": risk_cap_pips, "strategy": _catalog_id(match), "geometry_variant": entry_risk.geometry_variant}, policy,
      )
    route_plan = varied
    if entry_risk.geometry_variant == "g1":
      stop_basis_legs, stop_basis_ratios = list(route_plan.planned_leg_entry_prices), list(route_plan.planned_leg_volume_ratios)
  planned_route = route_plan.route
  planned_entry = _planned_entry_price(symbol, route_plan.planned_entry_price)
  ladder_room_price = max(targets) * pip if targets else 0.0
  absolute_room_price = 0.0
  if absolute_target is not None and math.isfinite(float(absolute_target)):
    absolute_room_price = (
      float(absolute_target) - planned_entry
      if direction == "BUY"
      else planned_entry - float(absolute_target)
    )
  if target_model == "fill_relative":
    remaining_price = ladder_room_price
  elif target_model == "absolute":
    remaining_price = absolute_room_price
  elif target_model == "hybrid":
    remaining_price = min(ladder_room_price, absolute_room_price)
  else:
    remaining_price = -1.0
  remaining_pips = max(0.0, remaining_price / pip)
  remaining_room_atr = (
    max(0.0, remaining_price) / atr
    if atr > 0 and math.isfinite(atr) else 0.0
  )
  stop_plan = None
  stop_plan_error: str | None = None
  stop_plan_error_measured: dict[str, Any] = {}
  stop_bounds_measured: dict[str, Any] = {}
  scalp_hard_cap: int | None = None
  opposing_zone = None
  # Scalp sizing is a configured volume-only 1.5x equity-table boost. Its
  # protective stop remains structural; volume must not reshape the entry or
  # invalidation geometry.
  range_scalp = is_scalp_strategy(
    str(getattr(match, "strategy", "") or ""),
    strategy_mode=str(getattr(match, "strategy_mode", "") or ""),
  )
  match_risk_multiplier = risk_multiplier_for_tier(
    str(getattr(match, "tier", None) or TIER_B),
    instrument_cfg,
    post_impulse=bool(
      getattr(match, "range_state", None) == "post_impulse_range"
    ),
    one_sided=str(getattr(match, "strategy", "") or "")
    == "One-Sided Range Reaction",
    range_scalp=range_scalp,
  )
  sizing_risk_multiplier = match_risk_multiplier * policy.risk_multiplier
  if not math.isfinite(sizing_risk_multiplier) or sizing_risk_multiplier <= 0:
    sizing_risk_multiplier = 1.0
  try:
    strategy_name = str(getattr(match, "strategy", ""))
    # Prefer effective remaining room (fitted / hybrid-capped) over the raw
    # ladder max so reaction SL tracks what the trade can actually reach.
    primary_tp = (
      remaining_pips
      if remaining_pips > 0
      else primary_tp_pips_from_match(match)
    )
    # Known ahead of the stop-bounds call so a wide room never collapses
    # [min, max] to a single point for a multi-leg group stop -- see
    # stop_bounds_for_reaction_room's for_group_stop docstring note.
    leg_prices = list(route_plan.planned_leg_entry_prices or ())
    leg_ratios = list(route_plan.planned_leg_volume_ratios or ())
    use_group_stop = (
      len(leg_prices) >= 2
      and len(leg_ratios) == len(leg_prices)
      and (
        entry_distribution == "zone_scale"
        or is_scalp_strategy(
          strategy_name,
          strategy_mode=str(getattr(match, "strategy_mode", "") or ""),
        )
      )
    )
    fixed_rr = False
    if symbol:
      from app.core.instrument_geometry import fixed_reward_risk
      fixed_rr = fixed_reward_risk(symbol, instrument_cfg) is not None
    go_bounds = (
      stop_bounds_from_go_envelope(
        match,
        for_group_stop=use_group_stop,
        fixed_rr=fixed_rr,
      )
      if go_origin else None
    )
    if go_bounds is not None:
      minimum_stop_pips, maximum_stop_pips, stop_bounds_measured = go_bounds
    else:
      (
        minimum_stop_pips,
        maximum_stop_pips,
        stop_bounds_measured,
      ) = stop_bounds_for_reaction_room(
        strategy=strategy_name,
        primary_tp_pips=primary_tp,
        pip_size=pip,
        cfg=instrument_cfg,
        for_group_stop=use_group_stop,
        symbol=symbol,
      )
    if is_m1_scalp_strategy(strategy_name):
      # The scalp ceiling is read here as well as from Go's stop envelope: Go publishes it, Python enforces it, so an
      # envelope computed under an older configuration (or none at all) can never lift it. The instrument stop floor and
      # cap never apply to a scalp.
      scalp_hard_cap = scalp_stop_limits(instrument_cfg)[1]
      if maximum_stop_pips > scalp_hard_cap:
        stop_bounds_measured = {
          **stop_bounds_measured,
          "stop_bounds_scalp_hard_capped_pips": scalp_hard_cap,
          "stop_bounds_pre_hard_cap_pips": maximum_stop_pips,
        }
        maximum_stop_pips = scalp_hard_cap
      if minimum_stop_pips > maximum_stop_pips:
        minimum_stop_pips = maximum_stop_pips
    if (
      is_reaction_strategy(strategy_name)
      or is_zone_strategy(strategy_name)
      or is_technique_or_confluence(strategy_name)
    ):
      reaction_cap = int(
        getattr(getattr(execution, "reaction", None), "stop_max_pips", 60)
        or 60
      )
      if maximum_stop_pips > reaction_cap:
        stop_bounds_measured = {
          **stop_bounds_measured,
          "stop_bounds_hard_capped_pips": reaction_cap,
          "stop_bounds_pre_hard_cap_pips": maximum_stop_pips,
        }
        maximum_stop_pips = reaction_cap
      if minimum_stop_pips > maximum_stop_pips:
        minimum_stop_pips = maximum_stop_pips
    if risk_cap_pips is not None:
      # SL60: the fixed stop replaces every other envelope of a risk-capped plan (Go's envelope no longer refuses a wide structure and its published cap is not the stop).
      # The stop is exactly the fixed distance from the shallow leg: a structural invalidation nearer than that is moved OUT to it (never in), so the three-leg ladder
      # 60 / 50 / 40 pips and the risk leg 15 pips from the stop always fit. A one-price entry (Trendline) has no ladder: its stop stays AE's invalidation, inside the fixed stop.
      fixed_int = int(math.floor(risk_cap_pips + 1e-9))
      stop_bounds_measured = {
        **stop_bounds_measured,
        "stop_bounds_risk_capped_pips": fixed_int,
        "stop_bounds_pre_hard_cap_pips": maximum_stop_pips,
      }
      if single_price:
        maximum_stop_pips = min(maximum_stop_pips, fixed_int)
        minimum_stop_pips = min(minimum_stop_pips, maximum_stop_pips)
      elif entry_risk.case_a_stop == "structural" and refined_zone is not None and refined_zone.case == "a":
        # PR-Q2b g1: the stop stays at the structural stop S (rounded outward), at most the fixed stop from the first leg.
        stop_bounds_measured = {**stop_bounds_measured, "stop_bounds_risk_capped_pips": fixed_int, "stop_bounds_case_a_structural": True}
        maximum_stop_pips, minimum_stop_pips = fixed_int, 0
      else:
        stop_bounds_measured = {**stop_bounds_measured, "stop_bounds_risk_capped_floor_pips": fixed_int, "stop_bounds_pre_floor_pips": minimum_stop_pips}
        maximum_stop_pips = minimum_stop_pips = fixed_int
    sweep_extreme = (
      trigger_wick_extreme
      if trigger_wick_extreme is not None
      else getattr(match, "sweep_extreme_price", None)
    )
    if sweep_extreme is None:
      sweep_extreme = getattr(
        match,
        "sweep_low" if direction == "BUY" else "sweep_high",
        None,
      )
    zone_low = (
      opposing_zone_low
      if opposing_zone_low is not None
      else getattr(match, "opposing_zone_low", None)
    )
    zone_high = (
      opposing_zone_high
      if opposing_zone_high is not None
      else getattr(match, "opposing_zone_high", None)
    )
    zone_id = (
      opposing_zone_id
      if opposing_zone_id is not None
      else getattr(match, "opposing_zone_id", None)
      or getattr(match, "zone_id", None)
    )
    # Range scalp with fitted target room ignores HTF opposing stop
    # push/reject; native room is the gate. Envelope still applies.
    if match_bypasses_opposing_structure(match):
      zone_low = zone_high = zone_id = None
    opposing_zone = opposing_zone_context_from_values(
      opposing_zone_low=zone_low,
      opposing_zone_high=zone_high,
      opposing_zone_id=(
        str(zone_id) if zone_id is not None else None
      ),
      direction=direction,
      atr=atr,
      pip_size=pip,
      cfg=SimpleNamespace(execution=execution),
    )
    digits = _instrument_digits("", instrument_cfg)
    structure_buffer_atr = float(execution.scaling.add.stop_buffer_atr)
    wick_buffer_atr = float(execution.stops.wick_stop_buffer_atr)
    if ltf_entry:
      stop_plan = _fixed_distance_stop(direction=direction, entry=planned_entry, stop_pips=float(ltf_stop_pips), pip_size=pip, digits=digits)
    elif go_origin and getattr(match, "go_invalidation_price", None) is not None:
      if reaction_anchored:
        _emit_metric(metric_sink, "go_invalidation_reaction_anchored", symbol, reaction_anchored_dims)
      if stop_budget_metric is not None:
        _emit_metric(metric_sink, stop_budget_metric, symbol, reaction_anchored_dims)
      _emit_metric(metric_sink, "go_structure_timeframe", symbol, reaction_anchored_dims)
      stop_plan = plan_go_invalidation_stop(
        direction=direction,
        entry_zone_low=low,
        entry_zone_high=high,
        planned_leg_prices=stop_basis_legs or leg_prices or [planned_entry],
        resolved_leg_volumes=stop_basis_ratios or leg_ratios or [1.0],
        invalidation_price=refined_zone.stop if refined_zone is not None else match.go_invalidation_price,
        minimum_stop_pips=minimum_stop_pips,
        maximum_stop_pips=maximum_stop_pips,
        pip_size=pip,
        digits=digits,
        # Go owns the technical invalidation, while Algo Bot owns the
        # execution-risk floor.  A Go invalidation that is tighter than the
        # configured FX envelope is widened to that floor; rejecting it here
        # recreated the live 3-pip/14-pip-stop failure this path is meant to
        # prevent.  The helper still enforces the configured maximum.
        enforce_minimum_stop=False,
        # RC-1 (corrected 2 Dec 2026): a structural stop nearer than the ceiling is moved out to exactly the ceiling from the shallow entry (the envelope floor, as before RC-1),
        # so the full three-leg ladder and the risk leg 15 pips from the stop fit; the ceiling is re-checked on the stop as rounded to the broker's tick. A one-price entry (Trendline) has no
        # ladder and no risk leg: its stop stays AE's invalidation, never widened.
        widen_to_minimum=not (risk_capped and single_price) and not (risk_capped and entry_risk.case_a_stop == "structural" and refined_zone is not None and refined_zone.case == "a"),
        enforce_rounded_maximum=scalp_hard_cap is not None or risk_capped,
        band_extension_pips=_band_extension_pips(
          match, low=low, high=high, pip_size=pip,
          max_stop_pips=(
            maximum_stop_pips if retest_ladder or execution_zone_expanded else None
          ),
        ),
      )
    elif is_m1_scalp_strategy(strategy_name):
      stop_plan = plan_scalp_invalidation_stop(
        direction=direction,
        entry_price=planned_entry,
        structure_swing=getattr(match, "structure_swing", None),
        zone_low=low,
        zone_high=high,
        pip_size=pip,
        digits=digits,
      )
    elif use_group_stop:
      # Absolute group SL is structural (one price beyond zone/entries/swing).
      # Envelope distance uses declared leg ratios as relative weights only —
      # never a fake planning total lots. Live equity sizes broker volume later
      # in C#; it must not reshape the published absolute stop.
      stop_plan = plan_group_protective_stop(
        direction=direction,
        entry_zone_low=low,
        entry_zone_high=high,
        planned_leg_prices=leg_prices,
        resolved_leg_volumes=leg_ratios,
        structure_swing=getattr(match, "structure_swing", None),
        atr=atr,
        structure_buffer_atr=structure_buffer_atr,
        sweep_extreme=sweep_extreme,
        wick_buffer_atr=wick_buffer_atr,
        minimum_stop_pips=minimum_stop_pips,
        maximum_stop_pips=maximum_stop_pips,
        pip_size=pip,
        digits=digits,
        opposing_zone=opposing_zone,
      )
    else:
      stop_plan = plan_protective_stop(
        direction=direction,
        entry_price=planned_entry,
        structure_swing=getattr(match, "structure_swing", None),
        atr=atr,
        structure_buffer_atr=structure_buffer_atr,
        sweep_extreme=sweep_extreme,
        wick_buffer_atr=wick_buffer_atr,
        minimum_stop_pips=minimum_stop_pips,
        maximum_stop_pips=maximum_stop_pips,
        pip_size=pip,
        digits=digits,
        opposing_zone=opposing_zone,
      )
  except ProtectiveStopError as exc:
    stop_plan_error = str(exc)
    stop_plan_error_measured = dict(getattr(exc, "measured", None) or {})
    if risk_capped and stop_plan_error in {"go_invalidation_not_beyond_buy_entries", "go_invalidation_not_beyond_sell_entries"}:
      # RC-1: a planned leg at or beyond the structural stop means the ladder does not fit between the entry and the stop: the ladder is unavailable, never completed with that leg.
      stop_plan_error_measured = {**stop_plan_error_measured, "stop_reject_detail": "risk_capped_leg_beyond_stop", "risk_cap_pips": risk_cap_pips, "route_stop_error": stop_plan_error}
      stop_plan_error = RISK_LADDER_UNAVAILABLE
    if risk_capped and stop_plan_error == "stop_exceeds_go_invalidation_envelope":
      # RC-1 names the stage: a ceiling exceeded only once the stop is rounded to the broker's tick, or by the geometry itself.
      stop_plan_error = (
        RISK_EXCEEDED_AFTER_ROUNDING
        if stop_plan_error_measured.get("stop_reject_detail") == "go_invalidation_over_max_after_rounding"
        else RISK_CAP_EXCEEDED
      )
    if reaction_anchored and stop_plan_error == "stop_exceeds_go_invalidation_envelope":
      _emit_metric(metric_sink, "go_invalidation_reaction_anchored_too_wide", symbol, reaction_anchored_dims)
  if (
    stop_plan is not None
    and (
      is_reaction_strategy(strategy_name)
      or is_zone_strategy(strategy_name)
      or is_technique_or_confluence(strategy_name)
    )
  ):
    reaction_cap = int(
      getattr(getattr(execution, "reaction", None), "stop_max_pips", 60)
      or 60
    )
    if float(stop_plan.final_stop_pips) > reaction_cap + 1e-9:
      stop_plan_error = "stop_exceeds_reaction_hard_cap"
      stop_plan_error_measured = {
        "final_stop_pips": float(stop_plan.final_stop_pips),
        "reaction_stop_max_pips": reaction_cap,
      }
      stop_plan = None
  if stop_plan is not None:
    # FX1 part C (optional, JPY pack): the instrument floor may widen a tight structural stop, but not beyond ``max_floor_widening_ratio`` times the
    # technical stop. Replay of the 115 JPY-pack trades since 4 Nov: widened >= 2x -0.28R (n 44) against +0.31R below 1.25x (n 36).
    widening_cap = getattr(getattr(execution, "reaction", None), "stop_floor_widening_max_ratio", None)
    base_pips = float(stop_plan.base_stop_pips)
    if widening_cap is not None and base_pips > 0 and float(stop_plan.final_stop_pips) / base_pips > float(widening_cap) + 1e-9:
      stop_plan_error = "stop_floor_widening_exceeded"
      stop_plan_error_measured = {
        "stop_widening_ratio": round(float(stop_plan.final_stop_pips) / base_pips, 4),
        "stop_floor_widening_max_ratio": float(widening_cap),
        "planned_base_stop_pips": base_pips,
        "planned_final_stop_pips": float(stop_plan.final_stop_pips),
      }
      stop_plan = None
  if stop_plan is not None and scalp_hard_cap is not None:
    # Whatever path planned the stop, a scalp's final stop is measured from every planned executable leg (the worst
    # entry included) to the absolute SL that will be sent, and is refused past the cap: never compressed to fit.
    scalp_leg_pips = [
      float((Decimal(str(price)) - stop_plan.final_stop_price if direction == "BUY" else stop_plan.final_stop_price - Decimal(str(price))) / Decimal(str(pip)))
      for price in (leg_prices or [planned_entry])
    ]
    furthest = max(scalp_leg_pips) if scalp_leg_pips else float(stop_plan.final_stop_pips)
    if max(furthest, float(stop_plan.final_stop_pips)) > scalp_hard_cap + 1e-9:
      stop_plan_error = "scalp_stop_exceeds_hard_cap"
      stop_plan_error_measured = {
        "stop_reject_detail": "scalp_stop_over_hard_cap",
        "scalp_stop_hard_cap_pips": scalp_hard_cap,
        "final_stop_pips": float(stop_plan.final_stop_pips),
        "furthest_leg_stop_pips": furthest,
        "planned_leg_stop_pips": scalp_leg_pips,
        "planned_stop_price": float(stop_plan.final_stop_price),
      }
      stop_plan = None
  if stop_plan is not None and risk_cap_pips is not None:
    # RC-1: the ceiling holds on EVERY executable leg against the absolute stop that will be sent (never on the average): the planned ladder, or the single entry.
    # A ladder is refused whole rather than completed with a leg past the ceiling or on the wrong side of the stop.
    violation = first_leg_violation(
      direction=direction, stop=stop_plan.final_stop_price, prices=leg_prices or [planned_entry], pip_size=pip, cap_pips=risk_cap_pips,
    )
    if violation is not None:
      beyond_stop = violation.stop_pips <= 0
      stop_plan_error = RISK_LADDER_UNAVAILABLE if beyond_stop else RISK_CAP_EXCEEDED
      stop_plan_error_measured = {
        "stop_reject_detail": "risk_capped_leg_beyond_stop" if beyond_stop else "risk_capped_leg_over_ceiling",
        "risk_cap_pips": risk_cap_pips,
        "offending_leg": violation.index + 1,
        "offending_leg_price": float(violation.price),
        "offending_leg_stop_pips": float(violation.stop_pips),
        "planned_stop_price": float(stop_plan.final_stop_price),
      }
      stop_plan = None
  reward_risk = (
    max(0.0, remaining_pips) / float(stop_plan.final_stop_pips)
    if stop_plan is not None and stop_plan.final_stop_pips > 0
    else 0.0
  )
  raw_risk_multiplier = getattr(match, "risk_multiplier", 1.0)
  if raw_risk_multiplier is not None:
    try:
      raw_risk_value = float(raw_risk_multiplier)
    except (TypeError, ValueError):
      raw_risk_value = float("nan")
    if not math.isfinite(raw_risk_value) or raw_risk_value <= 0:
      return ExecutionPolicyEvaluation(
        False,
        "invalid_risk_multiplier",
        "match risk multiplier must be within (0, max]",
        True,
        {"stamped_risk_multiplier": raw_risk_multiplier},
        policy,
      )
  # Never trust a stale stamped risk multiplier for volume: a match written
  # before a policy fix would keep booking the old value.
  stamped_risk_multiplier = float(
    1.0 if raw_risk_multiplier is None else raw_risk_multiplier
  )
  # range_scalp / match_risk_multiplier already resolved above. Scalp's
  # multiplier is volume-only and must never reshape its structural stop.
  # FX pack volume (manual.risk_multiplier=1.5) applies to autonomous
  # fixed_rr *reaction* only — never fold it into sizing_risk_multiplier
  # with the scalp multiplier. Scalp already books range_max; do not stack.
  instrument_volume_multiplier = 1.0
  if (
    not range_scalp
    and _instrument_fixed_targeting(
      symbol,
      instrument_cfg,
      strategy=str(getattr(match, "strategy", "") or ""),
    ) is not None
  ):
    instrument_volume_multiplier = _instrument_volume_multiplier(
      instrument_cfg,
    )
  effective_risk_multiplier = (
    sizing_risk_multiplier * instrument_volume_multiplier
  )
  normalized_regime = (
    "range" if regime == "range"
    else str(regime or "unknown").strip().lower()
  )
  planned_leg_entry_prices: list[float]
  if route_plan.planned_leg_entry_prices:
    planned_leg_entry_prices = [
      _planned_entry_price(symbol, float(price))
      for price in route_plan.planned_leg_entry_prices
    ]
  elif planned_route == "single_limit":
    planned_leg_entry_prices = [_planned_entry_price(symbol, planned_entry)]
  elif planned_route == "zone_split":
    proximal = high if direction == "BUY" else low
    midpoint = _planned_entry_price(symbol, (low + high) / 2.0)
    planned_leg_entry_prices = [
      _planned_entry_price(symbol, proximal),
      midpoint,
    ]
  else:
    planned_leg_entry_prices = []
  measured = {
    "policy_strategy": policy.strategy,
    "confluence": confluence,
    "min_confluence": policy.min_confluence,
    "zone_width_atr": round(zone_width_atr, 4),
    "max_zone_width_atr": policy.max_zone_width_atr,
    "remaining_target_room_pips": round(remaining_pips, 3),
    "remaining_target_room_atr": round(remaining_room_atr, 4),
    "min_target_room_atr": policy.min_target_room_atr,
    "reward_risk": round(reward_risk, 4),
    "min_reward_risk": policy.min_reward_risk,
    "policy_risk_multiplier": policy.risk_multiplier,
    "match_risk_multiplier": match_risk_multiplier,
    "stamped_risk_multiplier": stamped_risk_multiplier,
    "instrument_volume_multiplier": instrument_volume_multiplier,
    "effective_risk_multiplier": effective_risk_multiplier,
    "auto_entry_mode": auto_entry_mode,
    "order_type_preference": policy.order_type_preference,
    "entry_distribution": entry_distribution,
    "planned_execution_route": planned_route,
    "planned_market_immediate": route_plan.immediate_market,
    "planned_leg_entry_prices": planned_leg_entry_prices,
    "planned_leg_volume_ratios": [
      round(float(ratio), 6) for ratio in route_plan.planned_leg_volume_ratios
    ],
    "planned_ladder_ratio_profile": _ladder_ratio_profile(
      symbol=symbol, strategy=str(getattr(match, "strategy", "") or ""),
      ratios=route_plan.planned_leg_volume_ratios, settings=ladder_settings(instrument_cfg),
    ),
    "routing_reason": route_plan.routing_reason,
    "target_model": target_model,
    "target_reference_price": str(
      getattr(match, "target_reference_price", "broker_fill")
    ),
    "absolute_target_price": absolute_target,
    "planned_entry_price": planned_entry,
    "planned_entry_zone_low": _planned_entry_price(symbol, low),
    "planned_entry_zone_high": _planned_entry_price(symbol, high),
    "execution_zone_expanded": execution_zone_expanded,
    "risk_capped_entry": risk_capped,
    "execution_model": "single_price" if single_price else "zone",
    "execution_valid_until": getattr(match, "execution_valid_until", None) if single_price else None,
    "execution_proximity": getattr(match, "execution_proximity", None) if single_price else None,
    "planned_stop_error": stop_plan_error,
    "entry_plan_version": ENTRY_PLAN_VERSION,
    "regime": normalized_regime or "unknown",
    "permitted_regimes": list(policy.permitted_regimes),
    "structure_swing": getattr(match, "structure_swing", None),
    **opposing_zone_context_measured(opposing_zone),
    **stop_bounds_measured,
    **stop_plan_error_measured,
  }
  if stop_plan is not None:
    measured.update(stop_plan.candidate_fields(entry_price=stop_plan.entry_price))
  if refined_zone is not None:
    waiting_retest = (
      not single_price and not route_plan.immediate_market and (quote > high if direction == "BUY" else quote < low)
    )
    final_leg_prices = measured.get("planned_leg_entry_prices") or []
    stop_for_legs = stop_plan.final_stop_price if stop_plan is not None else refined_zone.stop
    # Target room before and after the refinement: the same absolute objective measured from Go's original proximal edge and from the entry actually planned (a fill-relative
    # ladder has no price objective: its room does not depend on the entry).
    original_proximal = float(refined_zone.original_high if direction == "BUY" else refined_zone.original_low)
    if absolute_target is not None and math.isfinite(float(absolute_target)):
      room_before = ((float(absolute_target) - original_proximal) if direction == "BUY" else (original_proximal - float(absolute_target))) / pip
    else:
      room_before = remaining_pips
    measured["target_room_before_refinement_pips"] = round(max(0.0, room_before), 3)
    # SL60 case d is the live state at publish, not a geometry: the first leg is already behind price (the quote is inside the ladder zone, or through it). The route's own
    # handling applies unchanged (a market fill inside the ladder, or ``price_through_entry``); it is counted next to the geometry case.
    if single_price:
      live_state = "single_price"
    elif (quote > high if direction == "BUY" else quote < low):
      live_state = "waiting"
    elif (quote < low if direction == "BUY" else quote > high):
      live_state = "through"
    else:
      live_state = "inside"
    if live_state in {"inside", "through"}:
      _emit_metric(metric_sink, "sl60_geometry", symbol, {"strategy": _catalog_id(match), "case": CASE_ALREADY_THROUGH})
    measured.update({
      **refined_zone.measured(),
      "sl60_live_state": live_state,
      "geometry_variant": entry_risk.geometry_variant,
      "risk_cap_pips": risk_cap_pips,
      "risk_capped_entry_reason": RISK_WAITING_RETEST if waiting_retest else refined_zone.reason,
      "risk_capped_leg_stop_pips": [
        float(leg.stop_pips) for leg in leg_risks(direction=direction, stop=stop_for_legs, prices=final_leg_prices, pip_size=pip)
      ] if final_leg_prices else [],
    })
  if (
    direction not in {"BUY", "SELL"}
    or not all(math.isfinite(value) for value in (spot_price, low, high))
    or low > high
    or not math.isfinite(atr)
    or atr <= 0
  ):
    return ExecutionPolicyEvaluation(
      False,
      "invalid_execution_geometry",
      "entry zone, direction, spot, or ATR is invalid",
      True,
      measured,
      policy,
    )
  if stop_plan is None:
    known_stop_errors = {
      "stop_exceeds_envelope_after_wick",
      "stop_exceeds_max_envelope",
      "stop_exceeds_envelope_furthest_leg",
      "stop_below_go_invalidation_envelope",
      "stop_exceeds_go_invalidation_envelope",
      "scalp_stop_exceeds_hard_cap",
      RISK_CAP_EXCEEDED,
      RISK_EXCEEDED_AFTER_ROUNDING,
      RISK_LADDER_UNAVAILABLE,
      "stop_floor_widening_exceeded",
      "go_invalidation_not_beyond_buy_entries",
      "go_invalidation_not_beyond_sell_entries",
      "stop_inside_opposing_zone",
      "stop_inside_entry_zone",
      "stop_not_beyond_planned_entries",
    }
    return ExecutionPolicyEvaluation(
      False,
      (
        stop_plan_error
        if stop_plan_error in known_stop_errors
        else "protective_stop_unavailable"
      ),
      stop_plan_error or "protective stop could not be planned",
      True,
      measured,
      policy,
    )
  if is_m1_scalp_strategy(str(getattr(match, "strategy", "") or "")):
    risk_pips = float(stop_plan.final_stop_pips)
    available_r = remaining_pips / risk_pips if risk_pips > 0 else 0.0
    # Quote-side spread and tick rounding can make a discovery-time 1R room
    # one pip smaller than the final broker-side stop (20p room vs 21p stop in
    # the existing XAU replay). Treat that as the intended 1R book; a material
    # shortfall still fails closed.
    room_tolerance_pips = max(1.0, risk_pips * 0.05)
    if remaining_pips + room_tolerance_pips + 1e-9 < risk_pips:
      measured.update({
        "target_policy_mode": "scalp_rr",
        "available_target_room_r": round(available_r, 4),
        "target_room_tolerance_pips": round(room_tolerance_pips, 3),
        "minimum_target_r": 1.0,
      })
      return ExecutionPolicyEvaluation(
        False,
        "scalp_room_below_1r",
        f"scalp requires at least 1R room; available {available_r:.2f}R",
        True,
        measured,
        policy,
      )
    target_r_multiples = (
      (1.0, 2.0)
      if remaining_pips + room_tolerance_pips + 1e-9 >= risk_pips * 2.0
      else (1.0,)
    )
    target_close_ratios = (0.5, 0.5) if len(target_r_multiples) == 2 else (1.0,)
    entry_value = Decimal(str(planned_entry))
    stop_value = stop_plan.final_stop_price
    risk_distance = abs(entry_value - stop_value)
    quantum = Decimal(1).scaleb(-_instrument_digits("", instrument_cfg))
    sign = Decimal("1") if direction == "BUY" else Decimal("-1")
    target_values = [
      (entry_value + sign * risk_distance * Decimal(str(multiple))).quantize(
        quantum,
        rounding=ROUND_HALF_UP,
      )
      for multiple in target_r_multiples
    ]
    target_pips_values = [
      abs(value - entry_value) / Decimal(str(pip))
      for value in target_values
    ]
    reward_risk = target_r_multiples[-1]
    measured.update({
      "target_policy_mode": "scalp_rr",
      "planned_target_r_multiples": [
        format(Decimal(str(value)), "f") for value in target_r_multiples
      ],
      "planned_target_prices": [format(value, "f") for value in target_values],
      "planned_target_pips": [
        format(value, "f") for value in target_pips_values
      ],
      "planned_target_close_ratios": [
        format(Decimal(str(value)), "f") for value in target_close_ratios
      ],
      "available_target_room_r": round(available_r, 4),
      "target_room_tolerance_pips": round(room_tolerance_pips, 3),
      "reward_risk": reward_risk,
      "min_reward_risk": 1.0,
    })
  fixed_targeting = _instrument_fixed_targeting(
    symbol,
    instrument_cfg,
    strategy=str(getattr(match, "strategy", "") or ""),
  )
  if fixed_targeting is not None:
    preferred_reward_risk = float(fixed_targeting.reward_risk)
    # PR-Q2b g4: one order at E2, but the targets stay where the three-leg ladder puts them (from E1).
    entry_value = Decimal(str(_planned_entry_price(symbol, basis_entry_price) if risk_capped and entry_risk.geometry_variant == "g4" else planned_entry))
    stop_value = stop_plan.final_stop_price
    risk_distance = abs(entry_value - stop_value)
    quantum = Decimal(1).scaleb(-_instrument_digits("", instrument_cfg))
    configured_target_r_multiples = tuple(
      float(value) for value in fixed_targeting.target_r_multiples
    )
    # A Go target is technical provenance, not the execution policy. In
    # particular, a one-target Go event must not collapse XAU's configured
    # 1R/2R/3R/4R ladder. A real opposing-barrier room value is still an
    # explicit cap when the worker supplies one.
    available_room = (
      float(available_target_room_pips)
      if available_target_room_pips is not None
      and math.isfinite(float(available_target_room_pips))
      else remaining_pips
      if target_model in {"absolute", "hybrid"} and not go_origin
      else None
    )

    def _fixed_target_geometry(
      multiples: tuple[float, ...],
    ) -> tuple[list[Decimal], list[Decimal]]:
      prices: list[Decimal] = []
      pips_values: list[Decimal] = []
      for raw_multiple in multiples:
        reward_distance = risk_distance * Decimal(str(raw_multiple))
        target_value = (
          entry_value + reward_distance
          if direction == "BUY"
          else entry_value - reward_distance
        ).quantize(quantum, rounding=ROUND_HALF_UP)
        prices.append(target_value)
        pips_values.append(
          abs(target_value - entry_value) / Decimal(str(pip))
        )
      return prices, pips_values

    target_r_multiples = configured_target_r_multiples
    target_close_ratios = tuple(
      float(value) for value in fixed_targeting.close_ratios
    )
    # A scalp books 1R and 2R, never the swing ladder gold's structural
    # strategies run (1R-4R). Production 2026-10-09: a range scalp carried
    # XAU's four targets on a scalp. FX's single 2R target is already within the
    # cap and is left alone.
    scalp_ladder_trimmed = False
    if is_scalp_strategy(
      str(getattr(match, "strategy", "") or ""),
      strategy_mode=str(getattr(match, "strategy_mode", "") or ""),
    ):
      kept = tuple(
        value for value in target_r_multiples
        if value <= SCALP_MAX_TARGET_R + 1e-9
      )
      if kept and len(kept) < len(target_r_multiples):
        target_r_multiples = kept
        target_close_ratios = (0.5, 0.5) if len(kept) == 2 else (1.0,)
        scalp_ladder_trimmed = True
    target_values, target_pips_values = _fixed_target_geometry(
      target_r_multiples,
    )
    preferred_target_pips = target_pips_values[-1]
    fallback_reward_risk = min(1.0, preferred_reward_risk)
    fallback_values, fallback_pips_values = _fixed_target_geometry(
      (fallback_reward_risk,),
    )
    fallback_target_pips = fallback_pips_values[-1]
    fallback_used = False
    reduced_ladder_used = False
    if (
      available_room is not None
      and available_room + 1e-9 < float(preferred_target_pips)
    ):
      # Dynamic exits (owner, 16 Dec 2026): when the structure in front of a non-scalp plan leaves room for the full ladder it keeps it (XAU: 1R-4R); when it does
      # not, the plan takes the shorter ladder the instrument declares (XAU: 1R and 2R) if the room reaches its last target, then the single 1R below.
      reduced = _room_reduced_ladder(fixed_targeting) if not scalp_ladder_trimmed else None
      if reduced is not None:
        reduced_values, reduced_pips = _fixed_target_geometry(reduced[0])
        if available_room + 1e-9 >= float(reduced_pips[-1]):
          target_r_multiples, target_close_ratios = reduced
          target_values, target_pips_values = reduced_values, reduced_pips
          reduced_ladder_used = True
    if (
      not reduced_ladder_used
      and available_room is not None
      and available_room + 1e-9 < float(preferred_target_pips)
    ):
      if available_room + 1e-9 >= float(fallback_target_pips):
        target_r_multiples = (fallback_reward_risk,)
        target_close_ratios = (1.0,)
        target_values = fallback_values
        target_pips_values = fallback_pips_values
        fallback_used = True
      else:
        measured.update({
          "target_policy_mode": "fixed_rr",
          "target_preferred_reward_risk": preferred_reward_risk,
          "target_fallback_reward_risk": fallback_reward_risk,
          "available_target_room_pips": round(available_room, 3),
          "preferred_target_pips": format(preferred_target_pips, "f"),
          "minimum_target_pips": format(fallback_target_pips, "f"),
          "breakeven_after_r": None,
        })
        if metric_sink is not None:
          metric_sink(
            "fixed_rr_room_below_1r",
            symbol,
            {
              "setup": str(getattr(match, "strategy", "") or "unknown"),
            },
          )
        return ExecutionPolicyEvaluation(
          False,
          "fixed_rr_room_insufficient",
          (
            f"adaptive fixed RR needs at least {fallback_reward_risk:.2f}R "
            f"({float(fallback_target_pips):.1f} pips), remaining "
            f"{available_room:.1f}"
          ),
          True,
          measured,
          policy,
        )
    final_target_pips = target_pips_values[-1]
    actual_reward_risk = (
      final_target_pips / (risk_distance / Decimal(str(pip)))
      if risk_distance > 0
      else Decimal("0")
    )
    reward_risk = float(actual_reward_risk)
    # Preferred path keeps configured BE; 1R fallback is all-or-nothing with
    # no runner, so breakeven_after_r is cleared.
    resolved_breakeven_after_r = None
    if not fallback_used:
      raw_be = getattr(fixed_targeting, "breakeven_after_r", None)
      if raw_be is not None:
        resolved_breakeven_after_r = float(raw_be)
    measured.update({
      "target_policy_mode": "fixed_rr",
      "target_reward_risk": round(reward_risk, 4),
      "target_preferred_reward_risk": preferred_reward_risk,
      "target_fallback_reward_risk": fallback_reward_risk,
      "target_room_fallback_used": fallback_used,
      "target_room_reduced_ladder": reduced_ladder_used,
      "planned_target_r_multiples": [
        format(Decimal(str(value)), "f")
        for value in target_r_multiples
      ],
      "planned_target_prices": [
        format(value, "f") for value in target_values
      ],
      "planned_target_pips": [
        format(value, "f") for value in target_pips_values
      ],
      "planned_target_close_ratios": [
        format(Decimal(str(value)), "f")
        for value in target_close_ratios
      ],
      "breakeven_after_r": resolved_breakeven_after_r,
      "reward_risk": round(reward_risk, 4),
      "min_reward_risk": fallback_reward_risk,
    })
    trail_after_r = getattr(fixed_targeting, "trail_after_r", None)
    trail_to_r = getattr(fixed_targeting, "trail_to_r", None)
    if (
      not fallback_used
      and not scalp_ladder_trimmed
      and trail_after_r is not None
      and trail_to_r is not None
    ):
      trail_after_index = next(
        index for index, value in enumerate(target_r_multiples)
        if math.isclose(
          value, float(trail_after_r), rel_tol=0.0, abs_tol=1e-9,
        )
      )
      trail_to_index = next(
        index for index, value in enumerate(target_r_multiples)
        if math.isclose(
          value, float(trail_to_r), rel_tol=0.0, abs_tol=1e-9,
        )
      )
      measured.update({
        "planned_trail_after_target_id": f"TP{trail_after_index + 1}",
        "planned_trail_to_target_id": f"TP{trail_to_index + 1}",
      })
    if available_room is not None:
      measured["available_target_room_pips"] = round(available_room, 3)
  if (
    not math.isfinite(effective_risk_multiplier)
    or effective_risk_multiplier <= 0
  ):
    return ExecutionPolicyEvaluation(
      False,
      "invalid_risk_multiplier",
      "effective autonomous risk multiplier must be within (0, max]",
      True,
      measured,
      policy,
    )
  max_risk_multiplier = 1.0
  if _profile_for(policy.strategy).execution.range_risk_ceiling:
    max_risk_multiplier = float(
      instrument_cfg.risk.sizing.range_max_risk_multiplier or 2.0
    )
    if not math.isfinite(max_risk_multiplier) or max_risk_multiplier <= 0:
      max_risk_multiplier = 2.0
  # Autonomous FX fixed_rr reaction may book pack volume (1.5× table).
  if fixed_targeting is not None:
    pack_ceiling = _instrument_volume_multiplier(instrument_cfg)
    if pack_ceiling > max_risk_multiplier:
      max_risk_multiplier = pack_ceiling
  if effective_risk_multiplier > max_risk_multiplier:
    return ExecutionPolicyEvaluation(
      False,
      "invalid_risk_multiplier",
      "effective autonomous risk multiplier must be within (0, max]",
      True,
      measured,
      policy,
    )
  if target_model not in {"absolute", "fill_relative", "hybrid"}:
    return ExecutionPolicyEvaluation(
      False,
      "invalid_target_model",
      f"unsupported target model {target_model}",
      True,
      measured,
      policy,
    )
  if target_model in {"absolute", "hybrid"} and (
    absolute_target is None or absolute_room_price <= 0
  ):
    return ExecutionPolicyEvaluation(
      False,
      "invalid_absolute_target_geometry",
      "absolute structural target is not ahead of the planned entry",
      True,
      measured,
      policy,
    )
  if target_model in {"fill_relative", "hybrid"} and not targets:
    return ExecutionPolicyEvaluation(
      False,
      "invalid_fill_relative_targets",
      "fill-relative target model requires a positive pip ladder",
      True,
      measured,
      policy,
    )
  preference_notes: list[dict[str, str]] = []
  if confluence < policy.min_confluence:
    preference_notes.append({
      "reason_code": "policy_confluence_below_minimum",
      "message": f"confluence {confluence} below {policy.min_confluence}",
    })
  if normalized_regime not in policy.permitted_regimes:
    preference_notes.append({
      "reason_code": "policy_regime_not_permitted",
      "message": f"{match.strategy} does not permit regime {normalized_regime}",
    })
  if zone_width_atr > policy.max_zone_width_atr:
    preference_notes.append({
      "reason_code": "policy_zone_too_wide",
      "message": (
        f"entry zone {zone_width_atr:.2f} ATR exceeds "
        f"{policy.max_zone_width_atr:.2f} ATR"
      ),
    })
  if remaining_room_atr < policy.min_target_room_atr:
    preference_notes.append({
      "reason_code": "policy_target_room_insufficient",
      "message": (
        f"remaining target room {remaining_room_atr:.2f} ATR below "
        f"{policy.min_target_room_atr:.2f} ATR"
      ),
    })
  if reward_risk < policy.min_reward_risk:
    preference_notes.append({
      "reason_code": "policy_reward_risk_insufficient",
      "message": (
        f"remaining reward/risk {reward_risk:.2f} below "
        f"{policy.min_reward_risk:.2f}"
      ),
    })
  if preference_notes:
    primary = preference_notes[0]
    return preference_allow(
      primary["reason_code"],
      primary["message"],
      {
        **measured,
        "preference_notes": preference_notes,
      },
      policy,
    )
  return ExecutionPolicyEvaluation(
    True,
    "policy_allowed",
    "strategy execution policy passed",
    False,
    measured,
    policy,
  )


def classify_tier(
  *,
  confluence: int,
  strategy: str,
  range_state: str | None = None,
  fallback_edge: bool = False,
  post_impulse: bool = False,
  one_sided: bool = False,
) -> str:
  """Tier A = full risk, Tier B = reduced risk, Tier C = preference telemetry."""
  if confluence < 1:
    return TIER_C
  if range_state == "provisional_range" or fallback_edge or one_sided:
    return TIER_B if confluence >= 2 else TIER_C
  if post_impulse or range_state == "post_impulse_range":
    return TIER_B
  if confluence >= 3:
    return TIER_A
  if confluence >= 2:
    return TIER_B
  return TIER_C


def risk_multiplier_for_tier(tier: str, cfg: Any | None = None, *, post_impulse: bool = False, one_sided: bool = False, range_scalp: bool = False) -> float:
  """Resolve volume multiplier for equity-table sizing.

  Owner 2026-09-18: non-scalp reaction/swing books its own full
  equity-table level; scalp books the configured 1.5x volume-only boost.
  - Reaction / swing books **full** equity-table lots on every quality
    tier (A/B/C). Tier stars remain card/telemetry only — live Trend
    Pullback ⭐⭐ was half-sizing to 0.05 on a $887 → 0.10 table because
    Tier B was 0.5.
  - ``post_impulse`` / ``one_sided`` may still soft-cap below full table
    when those flags apply.
  """
  if cfg is None:
    cfg = _default_runtime_cfg()
  # Strategy-match construction may call this helper with the root native
  # document, while execution-policy calls pass an instrument view.  Both
  # are valid native shapes; resolve the owning YAML section explicitly
  # instead of relying on the removed flattened settings facade.
  risk = getattr(cfg, "risk", None)
  if risk is None:
    risk = cfg.auto_algo.risk
  sizing = risk.sizing
  if range_scalp:
    scalp = float(sizing.range_max_risk_multiplier)
    return scalp if math.isfinite(scalp) and scalp > 0 else 1.5
  # Equity-table reaction: ignore tier A/B/C shrink.
  _ = tier
  mult = 1.0
  post = float(sizing.post_impulse_risk_multiplier)
  onesided = float(sizing.one_sided_range_risk_multiplier)
  if post_impulse:
    mult = min(mult, post)
  if one_sided:
    mult = min(mult, onesided)
  return max(0.0, mult)


def _section_drift_pips(cfg: Any, section: str | None, field: str) -> float | None:
  """Read one drift setting from the execution section a strategy names.

  None when the strategy names no section (it then has no configured minimum
  or hard cap and falls back to its own defaults).
  """
  if section is None:
    return None
  return float(getattr(getattr(cfg.execution, section), field))


def max_entry_drift_pips(
  *,
  strategy: str,
  atr: float,
  pip_size: float,
  remaining_target_room_pips: float | None,
  cfg: Any | None = None,
) -> tuple[float, dict[str, float]]:
  """Strategy-aware drift tolerance for the gap between when a setup formed
  and when the worker gets to evaluate it.

  Root cause of the 23-25 Jul frequency collapse: the previous formula was
  a bare min(configured, ATR x mult, room x 0.45) with no floor - on tight
  XAU M1 ATR this could collapse the effective tolerance to 3-5 pips, less
  than normal tick/poll latency, so a perfectly good reaction was routinely
  discarded as "moved too far" before the worker ever saw it.

  adaptive_floor = max(configured minimum, ATR-based drift) restores a
  latency-realistic floor without removing protection: `room_cap` and the
  strategy's own absolute hard cap still apply on top, so a setup whose
  target room is genuinely consumed, or that has moved further than any
  reasonable latency explains, is still capped/rejected.
  """
  if cfg is None:
    cfg = _default_runtime_cfg()
  policy = policy_for(strategy, cfg)
  execution = _profile_for(strategy).execution
  pip = pip_size if pip_size > 0 else 0.1
  atr_pips = (atr / pip) * policy.max_entry_drift_atr if atr > 0 else 0.0
  configured = policy.max_entry_drift_pips
  # Do NOT fold AUTO_TRADE_MAX_ENTRY_DISTANCE_PIPS into adaptive drift.
  # Adaptive drift is observation tolerance; executor distance is a separate
  # hard publication gate (see entry_distance.measure_entry_distance).
  section_min = _section_drift_pips(cfg, execution.drift_section, "min_entry_drift_pips")
  configured_minimum = 0.0 if section_min is None else section_min
  adaptive_floor = max(configured, configured_minimum, atr_pips)
  room_cap = float("inf")
  if remaining_target_room_pips is not None:
    room_cap = max(0.0, remaining_target_room_pips)
  section_hard = _section_drift_pips(cfg, execution.drift_section, "hard_entry_drift_pips")
  default_hard_cap = (
    configured if execution.hard_drift_default_pips is None
    else execution.hard_drift_default_pips
  )
  hard_cap = default_hard_cap if section_hard is None else section_hard
  limit = min(adaptive_floor, room_cap, hard_cap)
  measured = {
    "configured_pips": round(configured, 3),
    "atr_pips": round(atr_pips, 3),
    "adaptive_floor_pips": round(adaptive_floor, 3),
    "room_cap_pips": (
      round(room_cap, 3) if math.isfinite(room_cap) else -1.0
    ),
    "hard_cap_pips": round(hard_cap, 3),
    "effective_pips": round(max(0.0, limit), 3),
  }
  return max(0.0, limit), measured
