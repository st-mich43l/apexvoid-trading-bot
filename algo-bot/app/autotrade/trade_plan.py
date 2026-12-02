"""TradePlan V8 — Python's sole trade-planning contract.

Python declares a single, complete, versioned plan — exact entry instruction,
absolute stop, and absolute targets; C# consumes the plan and never
recomputes any of it.

There is no `planned_*` / `final_*` / `base_*` field family here, and no
counterpart in `ctrader-engine` that independently derives a route or a stop
to compare against these values. `TradePlan.validate()` only checks
execution-safety shape (numbers finite, stop on the correct side, targets
ordered) — it never re-derives the *values* themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from app.autotrade.strategy_names import resolve_strategy

TRADE_PLAN_VERSION = 8
TRADE_PLAN_SUPPORTED_VERSIONS = frozenset({8})

ENTRY_TYPE_MARKET_WATCH = "market_watch"
ENTRY_TYPE_MARKET = "market"
ENTRY_TYPE_SINGLE_LIMIT = "single_limit"
ENTRY_TYPE_LIMIT_LADDER = "limit_ladder"
ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE = "market_with_limit_scale"
ENTRY_TYPES = (
  ENTRY_TYPE_MARKET_WATCH,
  ENTRY_TYPE_MARKET,
  ENTRY_TYPE_SINGLE_LIMIT,
  ENTRY_TYPE_LIMIT_LADDER,
  ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE,
)

ORDER_TYPE_MARKET = "market"
ORDER_TYPE_LIMIT = "limit"
ORDER_TYPES = (ORDER_TYPE_MARKET, ORDER_TYPE_LIMIT)

DIRECTIONS = ("BUY", "SELL")


class TradePlanError(ValueError):
  """Raised when a TradePlan V8 payload is structurally invalid.

  This is a *shape* error (missing/malformed field, stop on the wrong side,
  targets out of order) — never a "C# disagrees with the derived value"
  error, because C# never derives a competing value.
  """


def _require(data: Mapping[str, Any], name: str) -> Any:
  if name not in data or data[name] is None:
    raise TradePlanError(f"{name} is required")
  return data[name]


def _decimal(value: Any, name: str) -> Decimal:
  try:
    result = Decimal(str(value))
  except Exception as exc:
    raise TradePlanError(f"{name} is not a valid number: {value!r}") from exc
  if not result.is_finite():
    raise TradePlanError(f"{name} must be finite: {value!r}")
  return result


def _direction(data: Mapping[str, Any], name: str = "direction") -> str:
  value = str(_require(data, name))
  if value not in DIRECTIONS:
    raise TradePlanError(f"{name} must be one of {DIRECTIONS}: {value!r}")
  return value


@dataclass(frozen=True)
class TradePlanAnalysis:
  strategy: str
  strategy_family: str
  direction: str
  context_timeframes: tuple[str, ...]
  formation_timeframe: str
  confirmation_timeframe: str
  formation_bar_ts: int
  confirmation_bar_ts: int
  score: float
  confluence: int
  bias: str
  regime: str
  reasons: tuple[str, ...] = ()
  tags: tuple[str, ...] = ()
  confluence_v1: int | None = None
  confluence_v2: int | None = None
  confluence_v2_raw: float | None = None
  confluence_scoring_version: str | None = None
  # 2026-09 (owner: "collect data 2 weeks to see if order that has good
  # math quality can process well than other or not") - carried from
  # StrategyMatch (already populated at detection time, see
  # detectors.py/scanner.py) through to the plan so worker.py can persist
  # them alongside the eventual fill/outcome in Postgres
  # (auto_trade_fills/auto_trade_results) for later correlation. Purely
  # descriptive telemetry, never a gate.
  math_fib_ratio: float | None = None
  math_velocity: float | None = None
  math_acceleration: float | None = None
  math_pd: float | None = None
  math_feature_version: int | None = None
  # MAD v2 context telemetry (§17) — descriptive only, never a gate.
  mad_version: int | None = None
  mad_phase: str | None = None
  mad_confidence: float | None = None
  mad_affinity: float | None = None
  mad_direction: str | None = None
  mad_sweep_side: str | None = None
  mad_reclaim: bool | None = None
  mad_range_quality_atr: float | None = None
  mad_break_distance_atr: float | None = None
  mad_displacement_atr: float | None = None
  mad_acceptance_closes: int | None = None
  mad_sweep_penetration_atr: float | None = None
  mad_reclaim_depth_atr: float | None = None
  mad_reason_code: str | None = None
  mad_timeframe: str | None = None
  mad_active: bool | None = None
  mad_alignment: str | None = None
  mad_alignment_reasons: list[str] | None = None
  mad_range_id: str | None = None
  mad_sequence_id: str | None = None
  mad_sequence_status: str | None = None
  structure_swing_class: str | None = None
  structure_zone_strength: str | None = None
  entry_plan_kind: str | None = None
  entry_plan_price: float | None = None
  entry_plan_room_r: float | None = None
  entry_plan_effective_risk: float | None = None
  # Candle Confirmation V2 context telemetry (§28) — descriptive only,
  # never a gate. See app/analysis/candle_evidence.py CandleEvidence.
  candle_version: int | None = None
  candle_primary_pattern: str | None = None
  candle_patterns: str | None = None
  candle_final_score: float | None = None
  candle_base_score: float | None = None
  candle_synergy_bonus: float | None = None
  candle_rejection_score: float | None = None
  candle_displacement_score: float | None = None
  candle_sequence_score: float | None = None
  candle_body_fraction: float | None = None
  candle_upper_wick_fraction: float | None = None
  candle_lower_wick_fraction: float | None = None
  candle_close_location: float | None = None
  candle_body_atr: float | None = None
  candle_range_atr: float | None = None
  candle_sweep: bool | None = None
  candle_sweep_penetration_atr: float | None = None
  candle_reclaim: bool | None = None
  candle_reclaim_depth_atr: float | None = None
  candle_engulfing: bool | None = None
  candle_doji: bool | None = None
  candle_compression_score: float | None = None
  candle_sequence_name: str | None = None
  candle_sequence_bars: int | None = None
  # Opposing Structure V2 context telemetry (2026-09 Key Level repair) —
  # descriptive only, never a gate. See
  # app/autotrade/structural_target_room.py OpposingStructureEvidence.
  key_level_opposing_zone_low: float | None = None
  key_level_opposing_zone_high: float | None = None
  key_level_opposing_zone_side: str | None = None
  opposing_zone_present: bool | None = None
  opposing_zone_side: str | None = None
  opposing_zone_low: float | None = None
  opposing_zone_high: float | None = None
  opposing_zone_tier: str | None = None
  opposing_zone_score: float | None = None
  opposing_zone_strength: float | None = None
  opposing_raw_room_price: float | None = None
  opposing_room_pips: float | None = None
  opposing_room_atr: float | None = None
  opposing_room_r: float | None = None
  opposing_before_tp1: bool | None = None
  opposing_displaced: bool | None = None
  opposing_mitigated: bool | None = None
  opposing_room_pressure: float | None = None
  opposing_risk_score: float | None = None
  opposing_action: str | None = None
  opposing_reason_code: str | None = None
  trendline_v2: dict[str, Any] | None = None

  def to_dict(self) -> dict:
    return {
      "strategy": self.strategy,
      "strategy_family": self.strategy_family,
      "direction": self.direction,
      "context_timeframes": list(self.context_timeframes),
      "formation_timeframe": self.formation_timeframe,
      "confirmation_timeframe": self.confirmation_timeframe,
      "formation_bar_ts": self.formation_bar_ts,
      "confirmation_bar_ts": self.confirmation_bar_ts,
      "score": self.score,
      "confluence": self.confluence,
      "bias": self.bias,
      "regime": self.regime,
      "reasons": list(self.reasons),
      "tags": list(self.tags),
      "confluence_v1": self.confluence_v1,
      "confluence_v2": self.confluence_v2,
      "confluence_v2_raw": self.confluence_v2_raw,
      "confluence_scoring_version": self.confluence_scoring_version,
      "math_fib_ratio": self.math_fib_ratio,
      "math_velocity": self.math_velocity,
      "math_acceleration": self.math_acceleration,
      "math_pd": self.math_pd,
      "math_feature_version": self.math_feature_version,
      "mad_version": self.mad_version,
      "mad_phase": self.mad_phase,
      "mad_confidence": self.mad_confidence,
      "mad_affinity": self.mad_affinity,
      "mad_direction": self.mad_direction,
      "mad_sweep_side": self.mad_sweep_side,
      "mad_reclaim": self.mad_reclaim,
      "mad_range_quality_atr": self.mad_range_quality_atr,
      "mad_break_distance_atr": self.mad_break_distance_atr,
      "mad_displacement_atr": self.mad_displacement_atr,
      "mad_acceptance_closes": self.mad_acceptance_closes,
      "mad_sweep_penetration_atr": self.mad_sweep_penetration_atr,
      "mad_reclaim_depth_atr": self.mad_reclaim_depth_atr,
      "mad_reason_code": self.mad_reason_code,
      "mad_timeframe": self.mad_timeframe,
      "mad_active": self.mad_active,
      "mad_alignment": self.mad_alignment,
      "mad_alignment_reasons": self.mad_alignment_reasons,
      "mad_range_id": self.mad_range_id,
      "mad_sequence_id": self.mad_sequence_id,
      "mad_sequence_status": self.mad_sequence_status,
      "structure_swing_class": self.structure_swing_class,
      "structure_zone_strength": self.structure_zone_strength,
      "entry_plan_kind": self.entry_plan_kind,
      "entry_plan_price": self.entry_plan_price,
      "entry_plan_room_r": self.entry_plan_room_r,
      "entry_plan_effective_risk": self.entry_plan_effective_risk,
      "candle_version": self.candle_version,
      "candle_primary_pattern": self.candle_primary_pattern,
      "candle_patterns": self.candle_patterns,
      "candle_final_score": self.candle_final_score,
      "candle_base_score": self.candle_base_score,
      "candle_synergy_bonus": self.candle_synergy_bonus,
      "candle_rejection_score": self.candle_rejection_score,
      "candle_displacement_score": self.candle_displacement_score,
      "candle_sequence_score": self.candle_sequence_score,
      "candle_body_fraction": self.candle_body_fraction,
      "candle_upper_wick_fraction": self.candle_upper_wick_fraction,
      "candle_lower_wick_fraction": self.candle_lower_wick_fraction,
      "candle_close_location": self.candle_close_location,
      "candle_body_atr": self.candle_body_atr,
      "candle_range_atr": self.candle_range_atr,
      "candle_sweep": self.candle_sweep,
      "candle_sweep_penetration_atr": self.candle_sweep_penetration_atr,
      "candle_reclaim": self.candle_reclaim,
      "candle_reclaim_depth_atr": self.candle_reclaim_depth_atr,
      "candle_engulfing": self.candle_engulfing,
      "candle_doji": self.candle_doji,
      "candle_compression_score": self.candle_compression_score,
      "candle_sequence_name": self.candle_sequence_name,
      "candle_sequence_bars": self.candle_sequence_bars,
      "key_level_opposing_zone_low": self.key_level_opposing_zone_low,
      "key_level_opposing_zone_high": self.key_level_opposing_zone_high,
      "key_level_opposing_zone_side": self.key_level_opposing_zone_side,
      "opposing_zone_present": self.opposing_zone_present,
      "opposing_zone_side": self.opposing_zone_side,
      "opposing_zone_low": self.opposing_zone_low,
      "opposing_zone_high": self.opposing_zone_high,
      "opposing_zone_tier": self.opposing_zone_tier,
      "opposing_zone_score": self.opposing_zone_score,
      "opposing_zone_strength": self.opposing_zone_strength,
      "opposing_raw_room_price": self.opposing_raw_room_price,
      "opposing_room_pips": self.opposing_room_pips,
      "opposing_room_atr": self.opposing_room_atr,
      "opposing_room_r": self.opposing_room_r,
      "opposing_before_tp1": self.opposing_before_tp1,
      "opposing_displaced": self.opposing_displaced,
      "opposing_mitigated": self.opposing_mitigated,
      "opposing_room_pressure": self.opposing_room_pressure,
      "opposing_risk_score": self.opposing_risk_score,
      "opposing_action": self.opposing_action,
      "opposing_reason_code": self.opposing_reason_code,
      "trendline_v2": self.trendline_v2,
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanAnalysis":
    # A plan can be re-read (trailing/BE/TP updates) long after it was first
    # published; a strategy rename must not leave already-published plans
    # showing the retired name for the rest of their life.
    raw_strategy = str(_require(data, "strategy"))
    resolved_strategy = resolve_strategy(raw_strategy)
    return cls(
      strategy=(
        resolved_strategy.canonical
        if resolved_strategy is not None
        else raw_strategy
      ),
      strategy_family=str(_require(data, "strategy_family")),
      direction=_direction(data),
      context_timeframes=tuple(data.get("context_timeframes") or ()),
      formation_timeframe=str(_require(data, "formation_timeframe")),
      confirmation_timeframe=str(_require(data, "confirmation_timeframe")),
      formation_bar_ts=int(_require(data, "formation_bar_ts")),
      confirmation_bar_ts=int(_require(data, "confirmation_bar_ts")),
      score=float(data.get("score", 0.0)),
      confluence=int(data.get("confluence", 0)),
      bias=str(_require(data, "bias")),
      regime=str(_require(data, "regime")),
      reasons=tuple(data.get("reasons") or ()),
      tags=tuple(data.get("tags") or ()),
      confluence_v1=(
        None if data.get("confluence_v1") is None
        else int(data["confluence_v1"])
      ),
      confluence_v2=(
        None if data.get("confluence_v2") is None
        else int(data["confluence_v2"])
      ),
      confluence_v2_raw=(
        None if data.get("confluence_v2_raw") is None
        else float(data["confluence_v2_raw"])
      ),
      confluence_scoring_version=(
        None if data.get("confluence_scoring_version") is None
        else str(data["confluence_scoring_version"])
      ),
      math_fib_ratio=(
        None if data.get("math_fib_ratio") is None
        else float(data["math_fib_ratio"])
      ),
      math_velocity=(
        None if data.get("math_velocity") is None
        else float(data["math_velocity"])
      ),
      math_acceleration=(
        None if data.get("math_acceleration") is None
        else float(data["math_acceleration"])
      ),
      math_pd=(
        None if data.get("math_pd") is None
        else float(data["math_pd"])
      ),
      math_feature_version=(
        None if data.get("math_feature_version") is None
        else int(data["math_feature_version"])
      ),
      mad_version=(
        None if data.get("mad_version") is None else int(data["mad_version"])
      ),
      mad_phase=(
        None if data.get("mad_phase") is None else str(data["mad_phase"])
      ),
      mad_confidence=(
        None if data.get("mad_confidence") is None
        else float(data["mad_confidence"])
      ),
      mad_affinity=(
        None if data.get("mad_affinity") is None
        else float(data["mad_affinity"])
      ),
      mad_direction=(
        None if data.get("mad_direction") is None
        else str(data["mad_direction"])
      ),
      mad_sweep_side=(
        None if data.get("mad_sweep_side") is None
        else str(data["mad_sweep_side"])
      ),
      mad_reclaim=(
        None if data.get("mad_reclaim") is None
        else bool(data["mad_reclaim"])
      ),
      mad_range_quality_atr=(
        None if data.get("mad_range_quality_atr") is None
        else float(data["mad_range_quality_atr"])
      ),
      mad_break_distance_atr=(
        None if data.get("mad_break_distance_atr") is None
        else float(data["mad_break_distance_atr"])
      ),
      mad_displacement_atr=(
        None if data.get("mad_displacement_atr") is None
        else float(data["mad_displacement_atr"])
      ),
      mad_acceptance_closes=(
        None if data.get("mad_acceptance_closes") is None
        else int(data["mad_acceptance_closes"])
      ),
      mad_sweep_penetration_atr=(
        None if data.get("mad_sweep_penetration_atr") is None
        else float(data["mad_sweep_penetration_atr"])
      ),
      mad_reclaim_depth_atr=(
        None if data.get("mad_reclaim_depth_atr") is None
        else float(data["mad_reclaim_depth_atr"])
      ),
      mad_reason_code=(
        None if data.get("mad_reason_code") is None
        else str(data["mad_reason_code"])
      ),
      mad_timeframe=None if data.get("mad_timeframe") is None else str(data["mad_timeframe"]),
      mad_active=None if data.get("mad_active") is None else bool(data["mad_active"]),
      mad_alignment=None if data.get("mad_alignment") is None else str(data["mad_alignment"]),
      mad_alignment_reasons=(
        None if data.get("mad_alignment_reasons") is None
        else [str(item) for item in data["mad_alignment_reasons"]]
      ),
      mad_range_id=None if data.get("mad_range_id") is None else str(data["mad_range_id"]),
      mad_sequence_id=None if data.get("mad_sequence_id") is None else str(data["mad_sequence_id"]),
      mad_sequence_status=None if data.get("mad_sequence_status") is None else str(data["mad_sequence_status"]),
      structure_swing_class=None if data.get("structure_swing_class") is None else str(data["structure_swing_class"]),
      structure_zone_strength=None if data.get("structure_zone_strength") is None else str(data["structure_zone_strength"]),
      entry_plan_kind=None if data.get("entry_plan_kind") is None else str(data["entry_plan_kind"]),
      entry_plan_price=None if data.get("entry_plan_price") is None else float(data["entry_plan_price"]),
      entry_plan_room_r=None if data.get("entry_plan_room_r") is None else float(data["entry_plan_room_r"]),
      entry_plan_effective_risk=None if data.get("entry_plan_effective_risk") is None else float(data["entry_plan_effective_risk"]),
      candle_version=(
        None if data.get("candle_version") is None
        else int(data["candle_version"])
      ),
      candle_primary_pattern=(
        None if data.get("candle_primary_pattern") is None
        else str(data["candle_primary_pattern"])
      ),
      candle_patterns=(
        None if data.get("candle_patterns") is None
        else str(data["candle_patterns"])
      ),
      candle_final_score=(
        None if data.get("candle_final_score") is None
        else float(data["candle_final_score"])
      ),
      candle_base_score=(
        None if data.get("candle_base_score") is None
        else float(data["candle_base_score"])
      ),
      candle_synergy_bonus=(
        None if data.get("candle_synergy_bonus") is None
        else float(data["candle_synergy_bonus"])
      ),
      candle_rejection_score=(
        None if data.get("candle_rejection_score") is None
        else float(data["candle_rejection_score"])
      ),
      candle_displacement_score=(
        None if data.get("candle_displacement_score") is None
        else float(data["candle_displacement_score"])
      ),
      candle_sequence_score=(
        None if data.get("candle_sequence_score") is None
        else float(data["candle_sequence_score"])
      ),
      candle_body_fraction=(
        None if data.get("candle_body_fraction") is None
        else float(data["candle_body_fraction"])
      ),
      candle_upper_wick_fraction=(
        None if data.get("candle_upper_wick_fraction") is None
        else float(data["candle_upper_wick_fraction"])
      ),
      candle_lower_wick_fraction=(
        None if data.get("candle_lower_wick_fraction") is None
        else float(data["candle_lower_wick_fraction"])
      ),
      candle_close_location=(
        None if data.get("candle_close_location") is None
        else float(data["candle_close_location"])
      ),
      candle_body_atr=(
        None if data.get("candle_body_atr") is None
        else float(data["candle_body_atr"])
      ),
      candle_range_atr=(
        None if data.get("candle_range_atr") is None
        else float(data["candle_range_atr"])
      ),
      candle_sweep=(
        None if data.get("candle_sweep") is None
        else bool(data["candle_sweep"])
      ),
      candle_sweep_penetration_atr=(
        None if data.get("candle_sweep_penetration_atr") is None
        else float(data["candle_sweep_penetration_atr"])
      ),
      candle_reclaim=(
        None if data.get("candle_reclaim") is None
        else bool(data["candle_reclaim"])
      ),
      candle_reclaim_depth_atr=(
        None if data.get("candle_reclaim_depth_atr") is None
        else float(data["candle_reclaim_depth_atr"])
      ),
      candle_engulfing=(
        None if data.get("candle_engulfing") is None
        else bool(data["candle_engulfing"])
      ),
      candle_doji=(
        None if data.get("candle_doji") is None
        else bool(data["candle_doji"])
      ),
      candle_compression_score=(
        None if data.get("candle_compression_score") is None
        else float(data["candle_compression_score"])
      ),
      candle_sequence_name=(
        None if data.get("candle_sequence_name") is None
        else str(data["candle_sequence_name"])
      ),
      candle_sequence_bars=(
        None if data.get("candle_sequence_bars") is None
        else int(data["candle_sequence_bars"])
      ),
      key_level_opposing_zone_low=(
        None if data.get("key_level_opposing_zone_low") is None
        else float(data["key_level_opposing_zone_low"])
      ),
      key_level_opposing_zone_high=(
        None if data.get("key_level_opposing_zone_high") is None
        else float(data["key_level_opposing_zone_high"])
      ),
      key_level_opposing_zone_side=(
        None if data.get("key_level_opposing_zone_side") is None
        else str(data["key_level_opposing_zone_side"])
      ),
      opposing_zone_present=(
        None if data.get("opposing_zone_present") is None
        else bool(data["opposing_zone_present"])
      ),
      opposing_zone_side=(
        None if data.get("opposing_zone_side") is None
        else str(data["opposing_zone_side"])
      ),
      opposing_zone_low=(
        None if data.get("opposing_zone_low") is None
        else float(data["opposing_zone_low"])
      ),
      opposing_zone_high=(
        None if data.get("opposing_zone_high") is None
        else float(data["opposing_zone_high"])
      ),
      opposing_zone_tier=(
        None if data.get("opposing_zone_tier") is None
        else str(data["opposing_zone_tier"])
      ),
      opposing_zone_score=(
        None if data.get("opposing_zone_score") is None
        else float(data["opposing_zone_score"])
      ),
      opposing_zone_strength=(
        None if data.get("opposing_zone_strength") is None
        else float(data["opposing_zone_strength"])
      ),
      opposing_raw_room_price=(
        None if data.get("opposing_raw_room_price") is None
        else float(data["opposing_raw_room_price"])
      ),
      opposing_room_pips=(
        None if data.get("opposing_room_pips") is None
        else float(data["opposing_room_pips"])
      ),
      opposing_room_atr=(
        None if data.get("opposing_room_atr") is None
        else float(data["opposing_room_atr"])
      ),
      opposing_room_r=(
        None if data.get("opposing_room_r") is None
        else float(data["opposing_room_r"])
      ),
      opposing_before_tp1=(
        None if data.get("opposing_before_tp1") is None
        else bool(data["opposing_before_tp1"])
      ),
      opposing_displaced=(
        None if data.get("opposing_displaced") is None
        else bool(data["opposing_displaced"])
      ),
      opposing_mitigated=(
        None if data.get("opposing_mitigated") is None
        else bool(data["opposing_mitigated"])
      ),
      opposing_room_pressure=(
        None if data.get("opposing_room_pressure") is None
        else float(data["opposing_room_pressure"])
      ),
      opposing_risk_score=(
        None if data.get("opposing_risk_score") is None
        else float(data["opposing_risk_score"])
      ),
      opposing_action=(
        None if data.get("opposing_action") is None
        else str(data["opposing_action"])
      ),
      opposing_reason_code=(
        None if data.get("opposing_reason_code") is None
        else str(data["opposing_reason_code"])
      ),
      trendline_v2=(
        dict(data["trendline_v2"])
        if isinstance(data.get("trendline_v2"), Mapping) else None
      ),
    )


@dataclass(frozen=True)
class TradePlanSourceStructure:
  structure_id: str
  kind: str
  timeframe: str
  low: Decimal
  high: Decimal
  invalidation_price: Decimal

  def to_dict(self) -> dict:
    return {
      "structure_id": self.structure_id,
      "kind": self.kind,
      "timeframe": self.timeframe,
      "low": str(self.low),
      "high": str(self.high),
      "invalidation_price": str(self.invalidation_price),
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanSourceStructure":
    low = _decimal(_require(data, "low"), "source_structure.low")
    high = _decimal(_require(data, "high"), "source_structure.high")
    if low >= high:
      raise TradePlanError("source_structure.low must be below source_structure.high")
    return cls(
      structure_id=str(_require(data, "structure_id")),
      kind=str(_require(data, "kind")),
      timeframe=str(_require(data, "timeframe")),
      low=low,
      high=high,
      invalidation_price=_decimal(
        _require(data, "invalidation_price"), "source_structure.invalidation_price",
      ),
    )


@dataclass(frozen=True)
class TradePlanEntryLeg:
  leg_id: str
  price: Decimal
  volume_ratio: Decimal
  # Optional: "market" | "limit". Required semantically for
  # market_with_limit_scale (L1 market, L2 limit). Omitted on classic
  # limit_ladder legs so the executor may use marketable-limit detection.
  order_type: str | None = None

  def to_dict(self) -> dict:
    payload = {
      "leg_id": self.leg_id,
      "price": str(self.price),
      "volume_ratio": str(self.volume_ratio),
    }
    if self.order_type is not None:
      payload["order_type"] = self.order_type
    return payload

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanEntryLeg":
    ratio = _decimal(_require(data, "volume_ratio"), "entry.legs[].volume_ratio")
    if ratio <= 0:
      raise TradePlanError(f"entry.legs[].volume_ratio must be positive: {ratio}")
    order_type = data.get("order_type")
    if order_type is not None:
      order_type = str(order_type)
      if order_type not in ORDER_TYPES:
        raise TradePlanError(
          f"entry.legs[].order_type must be one of {ORDER_TYPES}: {order_type!r}",
        )
    return cls(
      leg_id=str(_require(data, "leg_id")),
      price=_decimal(_require(data, "price"), "entry.legs[].price"),
      volume_ratio=ratio,
      order_type=order_type,
    )


RISK_LEG_ID = "RISK"


@dataclass(frozen=True)
class TradePlanRiskLeg:
  """The planner-declared "trade-off" risk leg: one extra resting limit order.

  It sits close to the stop (a deep fill if price nearly invalidates the setup
  before reversing) at a fixed lot size, outside the ladder's volume ratios. The
  planner owns its price and size; the executor places exactly this and never
  invents one.
  """

  price: Decimal
  lots: Decimal

  def to_dict(self) -> dict:
    return {"price": str(self.price), "lots": str(self.lots)}

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanRiskLeg":
    price = _decimal(_require(data, "price"), "entry.risk_leg.price")
    lots = _decimal(_require(data, "lots"), "entry.risk_leg.lots")
    if price <= 0:
      raise TradePlanError(f"entry.risk_leg.price must be positive: {price}")
    if lots <= 0:
      raise TradePlanError(f"entry.risk_leg.lots must be positive: {lots}")
    return cls(price=price, lots=lots)


@dataclass(frozen=True)
class TradePlanEntry:
  type: str
  expires_at: int
  zone_low: Decimal | None = None
  zone_high: Decimal | None = None
  activation: str | None = None
  price_side: str | None = None
  max_spread_ticks: int | None = None
  max_slippage_ticks: int | None = None
  order_price: Decimal | None = None
  legs: tuple[TradePlanEntryLeg, ...] = ()
  risk_leg: TradePlanRiskLeg | None = None
  # ZL-1: the least distance, in price units, the planner requires between neighbouring entry-leg prices (and between the risk leg and every entry leg). Declared
  # only on a ladder whose planner checked it (XAU); the executor enforces it on receipt and again against the live quote before each leg is submitted. None =
  # not declared (an older plan): validated as before.
  min_leg_spacing: Decimal | None = None
  # TL-LIVE-2: on a single_limit entry, how far (price units) the live quote may be beyond the order price, against the trade, before the executor refuses to submit
  # it (the line was left behind: never chased). None = no such guard (every older plan).
  proximity: Decimal | None = None
  # RC-1: the execution risk ceiling as a price distance. Declared only on a plan whose planner enforced it (standard XAU): every entry price this plan can fill at (each ladder
  # leg, the order price, the risk leg, the far edge of a market-watch zone) is at most this far from stop.price. The executor re-checks it on receipt and again against the live
  # executable quote before any order that fills at the market is submitted (a quote beyond it waits; it never fills past the ceiling and never moves the stop). None = not
  # declared (every older plan, FX, scalps).
  max_stop_distance: Decimal | None = None

  def to_dict(self) -> dict:
    payload = {
      "type": self.type,
      "zone_low": None if self.zone_low is None else str(self.zone_low),
      "zone_high": None if self.zone_high is None else str(self.zone_high),
      "activation": self.activation,
      "price_side": self.price_side,
      "max_spread_ticks": self.max_spread_ticks,
      "max_slippage_ticks": self.max_slippage_ticks,
      "order_price": None if self.order_price is None else str(self.order_price),
      "expires_at": self.expires_at,
      "legs": [leg.to_dict() for leg in self.legs],
    }
    if self.risk_leg is not None:
      payload["risk_leg"] = self.risk_leg.to_dict()
    if self.min_leg_spacing is not None:
      payload["min_leg_spacing"] = str(self.min_leg_spacing)
    if self.proximity is not None:
      payload["proximity"] = str(self.proximity)
    if self.max_stop_distance is not None:
      payload["max_stop_distance"] = str(self.max_stop_distance)
    return payload

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanEntry":
    entry_type = str(_require(data, "type"))
    if entry_type not in ENTRY_TYPES:
      raise TradePlanError(f"entry.type must be one of {ENTRY_TYPES}: {entry_type!r}")

    zone_low = data.get("zone_low")
    zone_high = data.get("zone_high")
    zone_low_d = None if zone_low is None else _decimal(zone_low, "entry.zone_low")
    zone_high_d = None if zone_high is None else _decimal(zone_high, "entry.zone_high")
    if zone_low_d is not None and zone_high_d is not None and zone_low_d >= zone_high_d:
      raise TradePlanError("entry.zone_low must be below entry.zone_high")

    order_price = data.get("order_price")
    order_price_d = None if order_price is None else _decimal(order_price, "entry.order_price")

    legs = tuple(TradePlanEntryLeg.from_dict(leg) for leg in data.get("legs") or ())

    if entry_type == ENTRY_TYPE_MARKET_WATCH:
      if zone_low_d is None or zone_high_d is None:
        raise TradePlanError("market_watch entry requires zone_low and zone_high")
      if not _require(data, "activation"):
        raise TradePlanError("market_watch entry requires activation")
      if str(_require(data, "price_side")) not in ("bid", "ask"):
        raise TradePlanError("market_watch entry.price_side must be 'bid' or 'ask'")
    elif entry_type == ENTRY_TYPE_MARKET:
      if order_price_d is None:
        raise TradePlanError("market entry requires order_price")
    elif entry_type == ENTRY_TYPE_SINGLE_LIMIT:
      if order_price_d is None:
        raise TradePlanError("single_limit entry requires order_price")
    elif entry_type == ENTRY_TYPE_LIMIT_LADDER:
      if not legs:
        raise TradePlanError("limit_ladder entry requires at least one leg")
      total_ratio = sum(leg.volume_ratio for leg in legs)
      if abs(total_ratio - Decimal("1")) > Decimal("0.0001"):
        raise TradePlanError(
          f"limit_ladder entry.legs volume_ratio must sum to 1.0, got {total_ratio}",
        )
    elif entry_type == ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE:
      if len(legs) < 2:
        raise TradePlanError(
          "market_with_limit_scale entry requires at least two legs",
        )
      total_ratio = sum(leg.volume_ratio for leg in legs)
      if abs(total_ratio - Decimal("1")) > Decimal("0.0001"):
        raise TradePlanError(
          "market_with_limit_scale entry.legs volume_ratio must sum to 1.0, "
          f"got {total_ratio}",
        )
      first_type = legs[0].order_type or ORDER_TYPE_MARKET
      second_type = legs[1].order_type or ORDER_TYPE_LIMIT
      if first_type != ORDER_TYPE_MARKET:
        raise TradePlanError(
          "market_with_limit_scale L1 order_type must be market",
        )
      if second_type != ORDER_TYPE_LIMIT:
        raise TradePlanError(
          "market_with_limit_scale L2 order_type must be limit",
        )

    raw_risk_leg = data.get("risk_leg")
    risk_leg = None
    if raw_risk_leg is not None:
      if entry_type not in (ENTRY_TYPE_LIMIT_LADDER, ENTRY_TYPE_MARKET_WITH_LIMIT_SCALE) or len(legs) < 2:
        raise TradePlanError(
          "entry.risk_leg requires a multi-leg limit_ladder or market_with_limit_scale entry",
        )
      risk_leg = TradePlanRiskLeg.from_dict(raw_risk_leg)

    raw_spacing = data.get("min_leg_spacing")
    min_leg_spacing = None
    if raw_spacing is not None:
      min_leg_spacing = _decimal(raw_spacing, "entry.min_leg_spacing")
      if min_leg_spacing <= 0:
        raise TradePlanError(f"entry.min_leg_spacing must be positive: {min_leg_spacing}")

    raw_proximity = data.get("proximity")
    proximity = None
    if raw_proximity is not None:
      proximity = _decimal(raw_proximity, "entry.proximity")
      if proximity < 0 or entry_type != ENTRY_TYPE_SINGLE_LIMIT:
        raise TradePlanError("entry.proximity must be >= 0 and is only valid on a single_limit entry")

    raw_max_stop = data.get("max_stop_distance")
    max_stop_distance = None
    if raw_max_stop is not None:
      max_stop_distance = _decimal(raw_max_stop, "entry.max_stop_distance")
      if max_stop_distance <= 0:
        raise TradePlanError(f"entry.max_stop_distance must be positive: {max_stop_distance}")

    return cls(
      type=entry_type,
      zone_low=zone_low_d,
      zone_high=zone_high_d,
      activation=data.get("activation"),
      price_side=data.get("price_side"),
      max_spread_ticks=data.get("max_spread_ticks"),
      max_slippage_ticks=data.get("max_slippage_ticks"),
      order_price=order_price_d,
      expires_at=int(_require(data, "expires_at")),
      legs=legs,
      risk_leg=risk_leg,
      min_leg_spacing=min_leg_spacing,
      proximity=proximity,
      max_stop_distance=max_stop_distance,
    )

  def entry_prices(self) -> tuple[Decimal, ...]:
    """Every price at which this entry could actually fill.

    Used only to validate the stop is on the correct side of every possible
    entry price — never to derive a *new* price.
    """
    if self.type == ENTRY_TYPE_MARKET_WATCH:
      assert self.zone_low is not None and self.zone_high is not None
      return (self.zone_low, self.zone_high)
    if self.type in (ENTRY_TYPE_MARKET, ENTRY_TYPE_SINGLE_LIMIT):
      assert self.order_price is not None
      return (self.order_price,)
    return tuple(leg.price for leg in self.legs)


@dataclass(frozen=True)
class TradePlanStop:
  type: str
  price: Decimal
  source: str
  structure_id: str | None = None
  reason: str = ""

  def to_dict(self) -> dict:
    return {
      "type": self.type,
      "price": str(self.price),
      "source": self.source,
      "structure_id": self.structure_id,
      "reason": self.reason,
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanStop":
    stop_type = str(_require(data, "type"))
    if stop_type != "absolute":
      raise TradePlanError(f"stop.type must be 'absolute': {stop_type!r}")
    price = _decimal(_require(data, "price"), "stop.price")
    if price <= 0:
      raise TradePlanError(f"stop.price must be positive: {price}")
    return cls(
      type=stop_type,
      price=price,
      source=str(_require(data, "source")),
      structure_id=data.get("structure_id"),
      reason=str(data.get("reason", "")),
    )


@dataclass(frozen=True)
class TradePlanTarget:
  target_id: str
  type: str
  price: Decimal
  close_ratio: Decimal

  def to_dict(self) -> dict:
    return {
      "target_id": self.target_id,
      "type": self.type,
      "price": str(self.price),
      "close_ratio": str(self.close_ratio),
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanTarget":
    target_type = str(_require(data, "type"))
    if target_type != "absolute":
      raise TradePlanError(f"target.type must be 'absolute': {target_type!r}")
    ratio = _decimal(_require(data, "close_ratio"), "target.close_ratio")
    if ratio <= 0 or ratio > 1:
      raise TradePlanError(f"target.close_ratio must be in (0, 1]: {ratio}")
    return cls(
      target_id=str(_require(data, "target_id")),
      type=target_type,
      price=_decimal(_require(data, "price"), "target.price"),
      close_ratio=ratio,
    )


@dataclass(frozen=True)
class TradePlanRisk:
  risk_percent: Decimal
  risk_multiplier: Decimal
  max_volume: int
  max_group_risk_percent: Decimal

  def to_dict(self) -> dict:
    return {
      "risk_percent": str(self.risk_percent),
      "risk_multiplier": str(self.risk_multiplier),
      "max_volume": self.max_volume,
      "max_group_risk_percent": str(self.max_group_risk_percent),
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanRisk":
    risk_percent = _decimal(_require(data, "risk_percent"), "risk.risk_percent")
    if risk_percent <= 0:
      raise TradePlanError(f"risk.risk_percent must be positive: {risk_percent}")
    return cls(
      risk_percent=risk_percent,
      risk_multiplier=_decimal(
        data.get("risk_multiplier", "1.0"), "risk.risk_multiplier",
      ),
      max_volume=int(_require(data, "max_volume")),
      max_group_risk_percent=_decimal(
        _require(data, "max_group_risk_percent"), "risk.max_group_risk_percent",
      ),
    )


@dataclass(frozen=True)
class TradePlanSizing:
  mode: str
  table_version: str
  entry_distribution: str
  leg_ratios: tuple[Decimal, ...] = ()

  def to_dict(self) -> dict:
    return {
      "mode": self.mode,
      "table_version": self.table_version,
      "entry_distribution": self.entry_distribution,
      "leg_ratios": [str(ratio) for ratio in self.leg_ratios],
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanSizing":
    mode = str(_require(data, "mode"))
    ratios = tuple(
      _decimal(value, "sizing.leg_ratios[]")
      for value in data.get("leg_ratios") or ()
    )
    return cls(
      mode=mode,
      table_version=str(_require(data, "table_version")),
      entry_distribution=str(_require(data, "entry_distribution")),
      leg_ratios=ratios,
    )


@dataclass(frozen=True)
class TradePlanManagement:
  be_after_target_id: str | None
  be_buffer_ticks: int
  never_worsen_stop: bool = True
  trail_after_target_id: str | None = None
  trail_to_target_id: str | None = None

  def to_dict(self) -> dict:
    return {
      "be_after_target_id": self.be_after_target_id,
      "be_buffer_ticks": self.be_buffer_ticks,
      "never_worsen_stop": self.never_worsen_stop,
      "trail_after_target_id": self.trail_after_target_id,
      "trail_to_target_id": self.trail_to_target_id,
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanManagement":
    return cls(
      be_after_target_id=data.get("be_after_target_id"),
      be_buffer_ticks=int(data.get("be_buffer_ticks", 0)),
      never_worsen_stop=bool(data.get("never_worsen_stop", True)),
      trail_after_target_id=data.get("trail_after_target_id"),
      trail_to_target_id=data.get("trail_to_target_id"),
    )


@dataclass(frozen=True)
class TradePlanExecutionPolicy:
  allow_market: bool = True
  allow_limit: bool = True
  allow_partial_fill: bool = True
  cancel_on_expiry: bool = True

  def to_dict(self) -> dict:
    return {
      "allow_market": self.allow_market,
      "allow_limit": self.allow_limit,
      "allow_partial_fill": self.allow_partial_fill,
      "cancel_on_expiry": self.cancel_on_expiry,
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanExecutionPolicy":
    return cls(
      allow_market=bool(data.get("allow_market", True)),
      allow_limit=bool(data.get("allow_limit", True)),
      allow_partial_fill=bool(data.get("allow_partial_fill", True)),
      cancel_on_expiry=bool(data.get("cancel_on_expiry", True)),
    )


@dataclass(frozen=True)
class TradePlanProvenance:
  analysis_engine_version: str
  market_map_id: str
  config_fingerprint: str
  confirmation_source: str = ""
  confirmation_bar_ts: int | None = None
  zone_episode_id: str | None = None

  def to_dict(self) -> dict:
    return {
      "analysis_engine_version": self.analysis_engine_version,
      "market_map_id": self.market_map_id,
      "config_fingerprint": self.config_fingerprint,
      "confirmation_source": self.confirmation_source,
      "confirmation_bar_ts": self.confirmation_bar_ts,
      "zone_episode_id": self.zone_episode_id,
    }

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlanProvenance":
    return cls(
      analysis_engine_version=str(data.get("analysis_engine_version", "")),
      market_map_id=str(data.get("market_map_id", "")),
      config_fingerprint=str(data.get("config_fingerprint", "")),
      confirmation_source=str(data.get("confirmation_source", "")),
      confirmation_bar_ts=(
        None
        if data.get("confirmation_bar_ts") is None
        else int(data["confirmation_bar_ts"])
      ),
      zone_episode_id=(
        None
        if data.get("zone_episode_id") is None
        else str(data["zone_episode_id"])
      ),
    )


@dataclass(frozen=True)
class TradePlan:
  plan_id: str
  thesis_id: str
  setup_id: str
  symbol: str
  created_at: int
  expires_at: int
  analysis: TradePlanAnalysis
  source_structure: TradePlanSourceStructure
  entry: TradePlanEntry
  stop: TradePlanStop
  targets: tuple[TradePlanTarget, ...]
  risk: TradePlanRisk
  management: TradePlanManagement
  execution_policy: TradePlanExecutionPolicy
  provenance: TradePlanProvenance
  version: int = TRADE_PLAN_VERSION
  sizing: TradePlanSizing | None = None
  # "scalp" | "standard"; None = absent = "standard" (plans published before the
  # field existed). Read by the cTrader opposite-exposure fence only.
  exposure_lane: str | None = None

  def to_dict(self) -> dict:
    payload = {
      "version": self.version,
      "plan_id": self.plan_id,
      "thesis_id": self.thesis_id,
      "setup_id": self.setup_id,
      "symbol": self.symbol,
      "created_at": self.created_at,
      "expires_at": self.expires_at,
      "analysis": self.analysis.to_dict(),
      "source_structure": self.source_structure.to_dict(),
      "entry": self.entry.to_dict(),
      "stop": self.stop.to_dict(),
      "targets": [target.to_dict() for target in self.targets],
      "risk": self.risk.to_dict(),
      "management": self.management.to_dict(),
      "execution_policy": self.execution_policy.to_dict(),
      "provenance": self.provenance.to_dict(),
    }
    if self.sizing is not None:
      payload["sizing"] = self.sizing.to_dict()
    if self.exposure_lane is not None:
      payload["exposure_lane"] = self.exposure_lane
    return payload

  @classmethod
  def from_dict(cls, data: Mapping[str, Any]) -> "TradePlan":
    version = int(_require(data, "version"))
    if version not in TRADE_PLAN_SUPPORTED_VERSIONS:
      raise TradePlanError(
        f"unsupported TradePlan version {version}, expected one of "
        f"{sorted(TRADE_PLAN_SUPPORTED_VERSIONS)}",
      )
    sizing_data = data.get("sizing")
    plan = cls(
      version=version,
      plan_id=str(_require(data, "plan_id")),
      thesis_id=str(_require(data, "thesis_id")),
      setup_id=str(_require(data, "setup_id")),
      symbol=str(_require(data, "symbol")),
      created_at=int(_require(data, "created_at")),
      expires_at=int(_require(data, "expires_at")),
      analysis=TradePlanAnalysis.from_dict(_require(data, "analysis")),
      source_structure=TradePlanSourceStructure.from_dict(
        _require(data, "source_structure"),
      ),
      entry=TradePlanEntry.from_dict(_require(data, "entry")),
      stop=TradePlanStop.from_dict(_require(data, "stop")),
      targets=tuple(
        TradePlanTarget.from_dict(target) for target in _require(data, "targets")
      ),
      risk=TradePlanRisk.from_dict(_require(data, "risk")),
      management=TradePlanManagement.from_dict(data.get("management") or {}),
      execution_policy=TradePlanExecutionPolicy.from_dict(
        data.get("execution_policy") or {},
      ),
      provenance=TradePlanProvenance.from_dict(data.get("provenance") or {}),
      sizing=(
        None if sizing_data is None else TradePlanSizing.from_dict(sizing_data)
      ),
      exposure_lane=(
        None if data.get("exposure_lane") is None else str(data["exposure_lane"])
      ),
    )
    plan.validate()
    return plan

  def validate(self) -> None:
    """Execution-safety shape checks only — never re-derives a value.

    Mirrors exactly what the C# TradePlan executor is allowed to check: the stop is
    finite and on the correct side of every possible entry price, and
    targets are ordered away from entry in the trade's direction. Anything
    beyond this (is the *strategy* right, is the *structure* right) is not
    this method's job — Python already decided that before building the
    plan, and C# must never re-decide it.
    """
    direction = self.analysis.direction
    entry_prices = self.entry.entry_prices()
    if not entry_prices:
      raise TradePlanError("entry has no resolvable prices")

    if direction == "BUY":
      if any(self.stop.price >= price for price in entry_prices):
        raise TradePlanError("BUY stop.price must be below every entry price")
    else:
      if any(self.stop.price <= price for price in entry_prices):
        raise TradePlanError("SELL stop.price must be above every entry price")

    risk_leg = self.entry.risk_leg
    if risk_leg is not None:
      if direction == "BUY" and self.stop.price >= risk_leg.price:
        raise TradePlanError("BUY stop.price must be below entry.risk_leg.price")
      if direction != "BUY" and self.stop.price <= risk_leg.price:
        raise TradePlanError("SELL stop.price must be above entry.risk_leg.price")

    ceiling = self.entry.max_stop_distance
    if ceiling is not None:
      # RC-1: a planner that declared the execution ceiling guarantees it on every price this entry can fill at, the risk leg included. A plan that breaks it is refused whole.
      risk_prices = list(entry_prices)
      if risk_leg is not None:
        risk_prices.append(risk_leg.price)
      for price in risk_prices:
        distance = price - self.stop.price if direction == "BUY" else self.stop.price - price
        if distance > ceiling:
          raise TradePlanError(
            f"entry price {price} is {distance} from stop.price, above the declared entry.max_stop_distance {ceiling} (risk_cap_exceeded_at_submission)"
          )

    spacing = self.entry.min_leg_spacing
    if spacing is not None and len(self.entry.legs) >= 2:
      # A planner that declared a spacing guarantees it: distinct prices, each deeper than the one before (BUY steps down, SELL up), every gap at least the
      # spacing, and a risk leg the same distance from every entry leg. A plan that breaks it is refused whole; nothing here re-derives a price.
      from app.autotrade.xau_ladder import ladder_geometry_problem

      leg_prices = [leg.price for leg in self.entry.legs]
      problem = ladder_geometry_problem(direction, leg_prices, min_spacing=spacing)
      if problem is None and risk_leg is not None and any(
        abs(risk_leg.price - price) < spacing for price in leg_prices
      ):
        problem = "risk_leg_collides_with_entry_leg"
      if problem is not None:
        raise TradePlanError(f"entry ladder geometry is invalid ({problem}): legs={[str(p) for p in leg_prices]} min_leg_spacing={spacing}")

    if not self.targets:
      raise TradePlanError("plan must declare at least one target")

    furthest_entry = max(entry_prices) if direction == "BUY" else min(entry_prices)
    prices = [target.price for target in self.targets]
    if direction == "BUY":
      if any(price <= furthest_entry for price in prices):
        raise TradePlanError("BUY targets must all be above the entry zone")
      if prices != sorted(prices):
        raise TradePlanError("BUY targets must be ordered TP1 < TP2 < TP3 ...")
    else:
      if any(price >= furthest_entry for price in prices):
        raise TradePlanError("SELL targets must all be below the entry zone")
      if prices != sorted(prices, reverse=True):
        raise TradePlanError("SELL targets must be ordered TP1 > TP2 > TP3 ...")

    total_ratio = sum(target.close_ratio for target in self.targets)
    if total_ratio > Decimal("1.0001"):
      raise TradePlanError(f"target close_ratio total exceeds 1.0: {total_ratio}")

    if self.management.be_after_target_id is not None:
      target_ids = {target.target_id for target in self.targets}
      if self.management.be_after_target_id not in target_ids:
        raise TradePlanError(
          f"management.be_after_target_id {self.management.be_after_target_id!r} "
          f"is not one of the declared targets {sorted(target_ids)}",
        )

    trail_after_id = self.management.trail_after_target_id
    trail_to_id = self.management.trail_to_target_id
    if (trail_after_id is None) != (trail_to_id is None):
      raise TradePlanError(
        "management.trail_after_target_id and trail_to_target_id "
        "must be set together",
      )
    if trail_after_id is not None and trail_to_id is not None:
      target_ids = [target.target_id for target in self.targets]
      if trail_after_id not in target_ids:
        raise TradePlanError(
          f"management.trail_after_target_id {trail_after_id!r} "
          f"is not one of the declared targets {target_ids}",
        )
      if trail_to_id not in target_ids:
        raise TradePlanError(
          f"management.trail_to_target_id {trail_to_id!r} "
          f"is not one of the declared targets {target_ids}",
        )
      trail_after_index = target_ids.index(trail_after_id)
      trail_to_index = target_ids.index(trail_to_id)
      if trail_to_index >= trail_after_index:
        raise TradePlanError(
          "management.trail_to_target_id must precede "
          "trail_after_target_id",
        )
      if trail_after_index >= len(target_ids) - 1:
        raise TradePlanError(
          "management.trail_after_target_id must precede the final target",
        )
