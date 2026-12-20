"""Typed scanner strategy matches consumed by ApexVoid Algo.

The scanner owns the complete price-action decision.  Once a detector emits a
``DetectionResult`` the strategy is matched; this contract transports that
decision without asking the Algo worker to confirm it again or route it by a
market-regime label.  The remaining checks are execution safety only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math

from app.analysis_client.provenance import GO_ORIGIN_TAG
from app.core.symbols import digits_for
from app.runtime.price_identity import price_token
from app.autotrade.execution_eligibility import ExecutionEligibility
from app.autotrade.strategy_identity import confluence_setup_id, structural_thesis_id
from app.autotrade.strategy_names import resolve_strategy
from app.autotrade.strategy_taxonomy import is_m1_scalp_match


STRATEGY_MATCH_VERSION = 1


@dataclass(frozen=True)
class StrategyMatch:
  version: int
  match_id: str
  symbol: str
  source_tf: str
  event_ts: str
  issued_at: int
  expires_at: int
  strategy: str
  strategy_mode: str
  direction: str
  key_level: float
  entry_low: float
  entry_high: float
  current_price: float
  confluence: int
  reasons: tuple[str, ...]
  atr: float
  structure_swing: float
  targets_pips: tuple[int, ...]
  # Go-origin opportunities carry an authoritative invalidation price.  It is
  # deliberately separate from ``structure_swing`` because the Python stop
  # planner adds its own ATR buffer to a swing, while a Go Candidate's
  # invalidation is already the complete technical stop fact.
  go_invalidation_price: float | None = None
  range_id: str | None = None
  range_low: float | None = None
  range_high: float | None = None
  full_take_profit_pips: int | None = None
  # M1 scalp only: the authoritative R-multiple for each targets_pips
  # entry, computed from the SAME stop distance the ladder itself was
  # built from the execution-owned scalp_ladder helper - never
  # re-derived from displayed card prices, which use an unrelated zone
  # edge as their pip-offset reference. Empty for every non-scalp match.
  scalp_target_r_multiples: tuple[float, ...] = ()
  tags: tuple[str, ...] = ()
  target_price: float | None = None
  tier: str = "A"
  risk_multiplier: float = 1.0
  family: str = ""
  range_state: str | None = None
  routing_hint: str | None = None
  structural_source: str = ""
  zone_id: str | None = None
  # Scanner-side merged confluence identity. When present, setup/card/order
  # all claim this exact zone rather than independently re-resolving it.
  confluence_zone_id: str | None = None
  level_id: str | None = None
  # Stable Mapped Zone Reaction identity (additive; absent on older matches).
  reaction_id: str | None = None
  thesis_id: str | None = None
  structural_zone_id: str | None = None
  # Raw Market Map zone bounds before proximal/spot execution expansion.
  structural_zone_low: float | None = None
  structural_zone_high: float | None = None
  touch_bar_ts: str | None = None
  confirmation_bar_ts: str | None = None
  reaction_type: str | None = None
  # M5 structural confirmation from scanner/detector (distinct from M1 trigger).
  m5_confirmation_bar_ts: str | None = None
  m5_reaction_type: str | None = None
  # Explicit execution target semantics. ``targets_pips`` are always
  # fill-relative; ``absolute_target_price`` is a structural cap/target.
  target_model: str = "fill_relative"
  target_reference_price: str = "broker_fill"
  absolute_target_price: float | None = None
  # Real analysis context for TradePlan V8 (app/autotrade/trade_plan_builder.py)
  # - populated from the DetectionResult/DetectionContext that produced this
  # match so the builder never has to derive bias/kind/timeframe from
  # direction (BUY => demand, BUY => bias up are exactly the forbidden
  # shortcuts per docs/execution.md). Additive, defaulted
  # fields so older cached matches still round-trip.
  structural_kind: str | None = None
  structural_timeframe: str | None = None
  htf_bias: str = ""
  regime_kind: str = ""
  # Resolved with_bias/counter_bias/neutral by the execution identity helper
  # support.bias_relationship). Distinct from strategy_mode, which also
  # carries non-bias identities like "scalp_m1"/"range_scalp" that real
  # trade-plan/taxonomy logic keys on — this field exists purely so card
  # rendering has an unambiguous bias signal to switch on. Additive/optional.
  bias_relationship: str | None = None
  execution_eligibility: ExecutionEligibility | None = None
  # Additive activation / location provenance (older Redis payloads omit these).
  entry_location_source: str | None = None
  entry_location_position: float | None = None
  entry_location_reason: str | None = None
  entry_activation_trigger: str | None = None
  entry_activation_trigger_ts: str | None = None
  # Soft math diagnostics for Telegram Math line (additive / optional).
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
  # AMD relation to this setup (Go mad v3): measured and classified by the Analysis
  # Engine, recorded here verbatim. Descriptive only; nothing reads it as a gate.
  mad_timeframe: str | None = None
  mad_active: bool | None = None
  mad_alignment: str | None = None
  mad_alignment_reasons: list[str] | None = None
  mad_range_id: str | None = None
  mad_sequence_id: str | None = None
  mad_sequence_status: str | None = None
  # Supply/demand structure and entry derivation (Go, SD-3/SD-5): recorded verbatim, never recomputed and never read by a decision.
  structure_swing_class: str | None = None
  structure_zone_strength: str | None = None
  entry_plan_kind: str | None = None
  entry_plan_price: float | None = None
  entry_plan_room_r: float | None = None
  entry_plan_effective_risk: float | None = None
  # Shadow confluence telemetry. ``confluence`` remains the selected gate.
  confluence_v1: int | None = None
  confluence_v2: int | None = None
  confluence_v2_raw: float | None = None
  confluence_scoring_version: str | None = None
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
  # Real liquidity extreme (Grab.pool.level) behind a genuine, non-induced
  # sweep-reclaim confirmation. Feeds execution_policy's sweep_extreme
  # wick-stop widening. None when there was no such sweep.
  sweep_extreme_price: float | None = None
  opposing_room_pressure: float | None = None
  opposing_risk_score: float | None = None
  opposing_action: str | None = None
  opposing_reason_code: str | None = None
  trendline_v2: dict[str, object] | None = None
  # Go's real per-instance strategy quality (analysis-engine's
  # StrategyQuality.Overall/Components) — additive/optional so older cached
  # matches and non-Go origins still round-trip. ``confluence`` remains the
  # legacy evidence-code count used for validity/admission floors; this is
  # the actual per-instance signal arbitration ranking should prefer.
  quality_overall: float | None = None
  quality_components: dict[str, float] | None = None
  # Go's cross-strategy arbitration decision (Phase 2, analysis.
  # opportunity.arbitration.v1) — additive/optional: absent until Go
  # publishes a decision for this match_id. See go_opportunity_policy.
  # on_arbitration_decision for how this is kept current.
  arbitration_status: str | None = None
  arbitration_reason_code: str | None = None
  # Go's cross-strategy thesis correlation. ``go_thesis_id`` is
  # the representative match_id of whichever group member ranks best;
  # every member of the group carries the same value.
  go_thesis_id: str | None = None
  go_merged_with: tuple[str, ...] = ()
  # Go's engine-owned stop-distance risk policy, read by
  # protective_stop.stop_bounds_from_go_envelope. Missing facts fail closed;
  # there is no Python strategy-family fallback.
  go_stop_envelope_floor_pips: float | None = None
  go_stop_envelope_cap_pips: float | None = None
  go_stop_envelope_desired_minimum_pips: float | None = None
  go_stop_envelope_source: str | None = None
  # The whole structure behind a zone-family setup on its own timeframe, as Go published it. Carried only (the root card no longer prints it); additive, older cached
  # matches omit it, and no policy, identity or statistic reads it.
  structure_timeframe: str | None = None
  structure_low: float | None = None
  structure_high: float | None = None
  structure_formed_at: int | None = None
  # TL-LIVE-2: how the setup is traded. "zone" (default, and every older cached match) trades entry_low..entry_high as a zone. "single_price" (Trendline only) trades
  # execution_price alone: entry_low == entry_high == execution_price, and the technical interaction corridor Go detected the touch in is kept in interaction_low/high
  # for display. The price is stale from execution_valid_until; execution_proximity is how far beyond it, against the trade, the quote may be before it is never chased.
  execution_model: str = "zone"
  execution_price: float | None = None
  execution_timeframe: str | None = None
  execution_projected_at: int | None = None
  execution_valid_until: int | None = None
  execution_proximity: float | None = None
  interaction_low: float | None = None
  interaction_high: float | None = None
  # PR-SW1: the HTF swing plan's whole technical analysis (Go-owned ``technical_context.swing``), for the swing lane only. None on every other match, and
  # then left out of the stored JSON so older payloads are byte-identical.
  swing: dict | None = None
  # PR-SD1: set by the worker on the copy it plans from once the lower-timeframe CHoCH triggered: the plan is ONE order with its stop exactly this many pips from
  # the fill (app.autotrade.ltf_choch). None everywhere else, never stored.
  ltf_choch_stop_pips: float | None = None
  # PR-SD1b: set with it when the quote is too far from the reaction for that stop: ONE limit order at this price instead, withdrawn at the given time. Never stored.
  ltf_choch_limit_price: float | None = None
  ltf_choch_entry_expires_at: int | None = None

  def to_json(self) -> str:
    payload = asdict(self)
    if payload.get("swing") is None:
      payload.pop("swing", None)
    for transient in ("ltf_choch_stop_pips", "ltf_choch_limit_price", "ltf_choch_entry_expires_at"):
      payload.pop(transient, None)
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)

  @classmethod
  def from_json(cls, raw: object) -> StrategyMatch | None:
    text = raw.decode() if isinstance(raw, bytes) else str(raw)
    try:
      payload = json.loads(text)
      # Redis candidates can outlive a strategy-name rename (7d TTL): a
      # candidate saved under the pre-rename name must still read back as
      # the current canonical name, not the stale one it was written with.
      raw_strategy = str(payload["strategy"])
      resolved_strategy = resolve_strategy(raw_strategy)
      result = cls(
        version=int(payload["version"]),
        match_id=str(payload["match_id"]),
        symbol=str(payload["symbol"]).upper(),
        source_tf=str(payload["source_tf"]).upper(),
        event_ts=str(payload["event_ts"]),
        issued_at=int(payload["issued_at"]),
        expires_at=int(payload["expires_at"]),
        strategy=(
          resolved_strategy.canonical
          if resolved_strategy is not None
          else raw_strategy
        ),
        strategy_mode=str(payload["strategy_mode"]),
        direction=str(payload["direction"]).upper(),
        key_level=float(payload["key_level"]),
        entry_low=float(payload["entry_low"]),
        entry_high=float(payload["entry_high"]),
        current_price=float(payload["current_price"]),
        confluence=int(payload["confluence"]),
        reasons=tuple(str(item) for item in payload.get("reasons", [])),
        atr=float(payload["atr"]),
        structure_swing=float(payload["structure_swing"]),
        go_invalidation_price=(
          None if payload.get("go_invalidation_price") is None
          else float(payload["go_invalidation_price"])
        ),
        targets_pips=tuple(int(item) for item in payload["targets_pips"]),
        range_id=(
          None if payload.get("range_id") is None else str(payload["range_id"])
        ),
        range_low=(
          None if payload.get("range_low") is None
          else float(payload["range_low"])
        ),
        range_high=(
          None if payload.get("range_high") is None
          else float(payload["range_high"])
        ),
        full_take_profit_pips=(
          None if payload.get("full_take_profit_pips") is None
          else int(payload["full_take_profit_pips"])
        ),
        scalp_target_r_multiples=tuple(
          float(item) for item in payload.get("scalp_target_r_multiples", [])
        ),
        tags=tuple(str(item) for item in payload.get("tags", [])),
        target_price=(
          None if payload.get("target_price") is None
          else float(payload["target_price"])
        ),
        tier=str(payload.get("tier") or "A").upper(),
        risk_multiplier=float(payload.get("risk_multiplier") or 1.0),
        family=str(payload.get("family") or ""),
        range_state=(
          None if payload.get("range_state") is None
          else str(payload["range_state"])
        ),
        routing_hint=(
          None if payload.get("routing_hint") is None
          else str(payload["routing_hint"])
        ),
        structural_source=str(
          payload.get("structural_source") or payload.get("strategy") or ""
        ),
        zone_id=(
          None if payload.get("zone_id") is None
          else str(payload["zone_id"])
        ),
        confluence_zone_id=(
          None if payload.get("confluence_zone_id") is None
          else str(payload["confluence_zone_id"])
        ),
        level_id=(
          None if payload.get("level_id") is None
          else str(payload["level_id"])
        ),
        reaction_id=(
          None if payload.get("reaction_id") is None
          else str(payload["reaction_id"])
        ),
        thesis_id=(
          None if payload.get("thesis_id") is None
          else str(payload["thesis_id"])
        ),
        structural_zone_id=(
          None if payload.get("structural_zone_id") is None
          else str(payload["structural_zone_id"])
        ),
        structural_zone_low=(
          None if payload.get("structural_zone_low") is None
          else float(payload["structural_zone_low"])
        ),
        structural_zone_high=(
          None if payload.get("structural_zone_high") is None
          else float(payload["structural_zone_high"])
        ),
        touch_bar_ts=(
          None if payload.get("touch_bar_ts") is None
          else str(payload["touch_bar_ts"])
        ),
        confirmation_bar_ts=(
          None if payload.get("confirmation_bar_ts") is None
          else str(payload["confirmation_bar_ts"])
        ),
        reaction_type=(
          None if payload.get("reaction_type") is None
          else str(payload["reaction_type"])
        ),
        m5_confirmation_bar_ts=(
          None if payload.get("m5_confirmation_bar_ts") is None
          else str(payload["m5_confirmation_bar_ts"])
        ),
        m5_reaction_type=(
          None if payload.get("m5_reaction_type") is None
          else str(payload["m5_reaction_type"])
        ),
        target_model=str(
          payload.get("target_model")
          or (
            "hybrid"
            if payload.get("target_price") is not None
            and payload.get("targets_pips")
            else "absolute"
            if payload.get("target_price") is not None
            else "fill_relative"
          )
        ).lower(),
        target_reference_price=str(
          payload.get("target_reference_price")
          or (
            "planned_entry"
            if payload.get("target_price") is not None
            else "broker_fill"
          )
        ).lower(),
        absolute_target_price=(
          float(payload["absolute_target_price"])
          if payload.get("absolute_target_price") is not None
          else float(payload["target_price"])
          if payload.get("target_price") is not None
          else None
        ),
        structural_kind=(
          None if payload.get("structural_kind") is None
          else str(payload["structural_kind"])
        ),
        structural_timeframe=(
          None if payload.get("structural_timeframe") is None
          else str(payload["structural_timeframe"])
        ),
        htf_bias=str(payload.get("htf_bias") or ""),
        regime_kind=str(payload.get("regime_kind") or ""),
        bias_relationship=(
          None if payload.get("bias_relationship") is None
          else str(payload["bias_relationship"])
        ),
        execution_eligibility=ExecutionEligibility.from_dict(
          payload.get("execution_eligibility"),
        ),
        entry_location_source=(
          None if payload.get("entry_location_source") is None
          else str(payload["entry_location_source"])
        ),
        entry_location_position=(
          None if payload.get("entry_location_position") is None
          else float(payload["entry_location_position"])
        ),
        entry_location_reason=(
          None if payload.get("entry_location_reason") is None
          else str(payload["entry_location_reason"])
        ),
        entry_activation_trigger=(
          None if payload.get("entry_activation_trigger") is None
          else str(payload["entry_activation_trigger"])
        ),
        entry_activation_trigger_ts=(
          None if payload.get("entry_activation_trigger_ts") is None
          else str(payload["entry_activation_trigger_ts"])
        ),
        math_fib_ratio=(
          None if payload.get("math_fib_ratio") is None
          else float(payload["math_fib_ratio"])
        ),
        math_velocity=(
          None if payload.get("math_velocity") is None
          else float(payload["math_velocity"])
        ),
        math_acceleration=(
          None if payload.get("math_acceleration") is None
          else float(payload["math_acceleration"])
        ),
        math_pd=(
          None if payload.get("math_pd") is None
          else float(payload["math_pd"])
        ),
        math_feature_version=(
          None if payload.get("math_feature_version") is None
          else int(payload["math_feature_version"])
        ),
        mad_version=(
          None if payload.get("mad_version") is None
          else int(payload["mad_version"])
        ),
        mad_phase=(
          None if payload.get("mad_phase") is None else str(payload["mad_phase"])
        ),
        mad_confidence=(
          None if payload.get("mad_confidence") is None
          else float(payload["mad_confidence"])
        ),
        mad_affinity=(
          None if payload.get("mad_affinity") is None
          else float(payload["mad_affinity"])
        ),
        mad_direction=(
          None if payload.get("mad_direction") is None
          else str(payload["mad_direction"])
        ),
        mad_sweep_side=(
          None if payload.get("mad_sweep_side") is None
          else str(payload["mad_sweep_side"])
        ),
        mad_reclaim=(
          None if payload.get("mad_reclaim") is None
          else bool(payload["mad_reclaim"])
        ),
        mad_range_quality_atr=(
          None if payload.get("mad_range_quality_atr") is None
          else float(payload["mad_range_quality_atr"])
        ),
        mad_break_distance_atr=(
          None if payload.get("mad_break_distance_atr") is None
          else float(payload["mad_break_distance_atr"])
        ),
        mad_displacement_atr=(
          None if payload.get("mad_displacement_atr") is None
          else float(payload["mad_displacement_atr"])
        ),
        mad_acceptance_closes=(
          None if payload.get("mad_acceptance_closes") is None
          else int(payload["mad_acceptance_closes"])
        ),
        mad_sweep_penetration_atr=(
          None if payload.get("mad_sweep_penetration_atr") is None
          else float(payload["mad_sweep_penetration_atr"])
        ),
        mad_reclaim_depth_atr=(
          None if payload.get("mad_reclaim_depth_atr") is None
          else float(payload["mad_reclaim_depth_atr"])
        ),
        mad_reason_code=(
          None if payload.get("mad_reason_code") is None
          else str(payload["mad_reason_code"])
        ),
        mad_timeframe=None if payload.get("mad_timeframe") is None else str(payload["mad_timeframe"]),
        mad_active=None if payload.get("mad_active") is None else bool(payload["mad_active"]),
        mad_alignment=None if payload.get("mad_alignment") is None else str(payload["mad_alignment"]),
        mad_alignment_reasons=(
          None if payload.get("mad_alignment_reasons") is None
          else [str(item) for item in payload["mad_alignment_reasons"]]
        ),
        mad_range_id=None if payload.get("mad_range_id") is None else str(payload["mad_range_id"]),
        mad_sequence_id=None if payload.get("mad_sequence_id") is None else str(payload["mad_sequence_id"]),
        mad_sequence_status=(
          None if payload.get("mad_sequence_status") is None else str(payload["mad_sequence_status"])
        ),
        structure_swing_class=None if payload.get("structure_swing_class") is None else str(payload["structure_swing_class"]),
        structure_zone_strength=None if payload.get("structure_zone_strength") is None else str(payload["structure_zone_strength"]),
        entry_plan_kind=None if payload.get("entry_plan_kind") is None else str(payload["entry_plan_kind"]),
        entry_plan_price=None if payload.get("entry_plan_price") is None else float(payload["entry_plan_price"]),
        entry_plan_room_r=None if payload.get("entry_plan_room_r") is None else float(payload["entry_plan_room_r"]),
        entry_plan_effective_risk=(
          None if payload.get("entry_plan_effective_risk") is None else float(payload["entry_plan_effective_risk"])
        ),
        confluence_v1=(
          None if payload.get("confluence_v1") is None
          else int(payload["confluence_v1"])
        ),
        confluence_v2=(
          None if payload.get("confluence_v2") is None
          else int(payload["confluence_v2"])
        ),
        confluence_v2_raw=(
          None if payload.get("confluence_v2_raw") is None
          else float(payload["confluence_v2_raw"])
        ),
        confluence_scoring_version=(
          None if payload.get("confluence_scoring_version") is None
          else str(payload["confluence_scoring_version"])
        ),
        candle_version=(
          None if payload.get("candle_version") is None
          else int(payload["candle_version"])
        ),
        candle_primary_pattern=(
          None if payload.get("candle_primary_pattern") is None
          else str(payload["candle_primary_pattern"])
        ),
        candle_patterns=(
          None if payload.get("candle_patterns") is None
          else str(payload["candle_patterns"])
        ),
        candle_final_score=(
          None if payload.get("candle_final_score") is None
          else float(payload["candle_final_score"])
        ),
        candle_base_score=(
          None if payload.get("candle_base_score") is None
          else float(payload["candle_base_score"])
        ),
        candle_synergy_bonus=(
          None if payload.get("candle_synergy_bonus") is None
          else float(payload["candle_synergy_bonus"])
        ),
        candle_rejection_score=(
          None if payload.get("candle_rejection_score") is None
          else float(payload["candle_rejection_score"])
        ),
        candle_displacement_score=(
          None if payload.get("candle_displacement_score") is None
          else float(payload["candle_displacement_score"])
        ),
        candle_sequence_score=(
          None if payload.get("candle_sequence_score") is None
          else float(payload["candle_sequence_score"])
        ),
        candle_body_fraction=(
          None if payload.get("candle_body_fraction") is None
          else float(payload["candle_body_fraction"])
        ),
        candle_upper_wick_fraction=(
          None if payload.get("candle_upper_wick_fraction") is None
          else float(payload["candle_upper_wick_fraction"])
        ),
        candle_lower_wick_fraction=(
          None if payload.get("candle_lower_wick_fraction") is None
          else float(payload["candle_lower_wick_fraction"])
        ),
        candle_close_location=(
          None if payload.get("candle_close_location") is None
          else float(payload["candle_close_location"])
        ),
        candle_body_atr=(
          None if payload.get("candle_body_atr") is None
          else float(payload["candle_body_atr"])
        ),
        candle_range_atr=(
          None if payload.get("candle_range_atr") is None
          else float(payload["candle_range_atr"])
        ),
        candle_sweep=(
          None if payload.get("candle_sweep") is None
          else bool(payload["candle_sweep"])
        ),
        candle_sweep_penetration_atr=(
          None if payload.get("candle_sweep_penetration_atr") is None
          else float(payload["candle_sweep_penetration_atr"])
        ),
        candle_reclaim=(
          None if payload.get("candle_reclaim") is None
          else bool(payload["candle_reclaim"])
        ),
        candle_reclaim_depth_atr=(
          None if payload.get("candle_reclaim_depth_atr") is None
          else float(payload["candle_reclaim_depth_atr"])
        ),
        candle_engulfing=(
          None if payload.get("candle_engulfing") is None
          else bool(payload["candle_engulfing"])
        ),
        candle_doji=(
          None if payload.get("candle_doji") is None
          else bool(payload["candle_doji"])
        ),
        candle_compression_score=(
          None if payload.get("candle_compression_score") is None
          else float(payload["candle_compression_score"])
        ),
        candle_sequence_name=(
          None if payload.get("candle_sequence_name") is None
          else str(payload["candle_sequence_name"])
        ),
        candle_sequence_bars=(
          None if payload.get("candle_sequence_bars") is None
          else int(payload["candle_sequence_bars"])
        ),
        key_level_opposing_zone_low=(
          None if payload.get("key_level_opposing_zone_low") is None
          else float(payload["key_level_opposing_zone_low"])
        ),
        key_level_opposing_zone_high=(
          None if payload.get("key_level_opposing_zone_high") is None
          else float(payload["key_level_opposing_zone_high"])
        ),
        key_level_opposing_zone_side=(
          None if payload.get("key_level_opposing_zone_side") is None
          else str(payload["key_level_opposing_zone_side"])
        ),
        opposing_zone_present=(
          None if payload.get("opposing_zone_present") is None
          else bool(payload["opposing_zone_present"])
        ),
        opposing_zone_side=(
          None if payload.get("opposing_zone_side") is None
          else str(payload["opposing_zone_side"])
        ),
        opposing_zone_low=(
          None if payload.get("opposing_zone_low") is None
          else float(payload["opposing_zone_low"])
        ),
        opposing_zone_high=(
          None if payload.get("opposing_zone_high") is None
          else float(payload["opposing_zone_high"])
        ),
        opposing_zone_tier=(
          None if payload.get("opposing_zone_tier") is None
          else str(payload["opposing_zone_tier"])
        ),
        opposing_zone_score=(
          None if payload.get("opposing_zone_score") is None
          else float(payload["opposing_zone_score"])
        ),
        opposing_zone_strength=(
          None if payload.get("opposing_zone_strength") is None
          else float(payload["opposing_zone_strength"])
        ),
        opposing_raw_room_price=(
          None if payload.get("opposing_raw_room_price") is None
          else float(payload["opposing_raw_room_price"])
        ),
        opposing_room_pips=(
          None if payload.get("opposing_room_pips") is None
          else float(payload["opposing_room_pips"])
        ),
        opposing_room_atr=(
          None if payload.get("opposing_room_atr") is None
          else float(payload["opposing_room_atr"])
        ),
        opposing_room_r=(
          None if payload.get("opposing_room_r") is None
          else float(payload["opposing_room_r"])
        ),
        opposing_before_tp1=(
          None if payload.get("opposing_before_tp1") is None
          else bool(payload["opposing_before_tp1"])
        ),
        opposing_displaced=(
          None if payload.get("opposing_displaced") is None
          else bool(payload["opposing_displaced"])
        ),
        opposing_mitigated=(
          None if payload.get("opposing_mitigated") is None
          else bool(payload["opposing_mitigated"])
        ),
        opposing_room_pressure=(
          None if payload.get("opposing_room_pressure") is None
          else float(payload["opposing_room_pressure"])
        ),
        opposing_risk_score=(
          None if payload.get("opposing_risk_score") is None
          else float(payload["opposing_risk_score"])
        ),
        opposing_action=(
          None if payload.get("opposing_action") is None
          else str(payload["opposing_action"])
        ),
        opposing_reason_code=(
          None if payload.get("opposing_reason_code") is None
          else str(payload["opposing_reason_code"])
        ),
        sweep_extreme_price=(
          None if payload.get("sweep_extreme_price") is None
          else float(payload["sweep_extreme_price"])
        ),
        trendline_v2=(
          dict(payload["trendline_v2"])
          if isinstance(payload.get("trendline_v2"), dict) else None
        ),
        quality_overall=(
          None if payload.get("quality_overall") is None
          else float(payload["quality_overall"])
        ),
        quality_components=(
          {str(k): float(v) for k, v in payload["quality_components"].items()}
          if isinstance(payload.get("quality_components"), dict) else None
        ),
        arbitration_status=(
          None if payload.get("arbitration_status") is None
          else str(payload["arbitration_status"])
        ),
        arbitration_reason_code=(
          None if payload.get("arbitration_reason_code") is None
          else str(payload["arbitration_reason_code"])
        ),
        go_thesis_id=(
          None if payload.get("go_thesis_id") is None
          else str(payload["go_thesis_id"])
        ),
        go_merged_with=tuple(
          str(item) for item in payload.get("go_merged_with", [])
        ),
        go_stop_envelope_floor_pips=(
          None if payload.get("go_stop_envelope_floor_pips") is None
          else float(payload["go_stop_envelope_floor_pips"])
        ),
        go_stop_envelope_cap_pips=(
          None if payload.get("go_stop_envelope_cap_pips") is None
          else float(payload["go_stop_envelope_cap_pips"])
        ),
        go_stop_envelope_desired_minimum_pips=(
          None if payload.get("go_stop_envelope_desired_minimum_pips") is None
          else float(payload["go_stop_envelope_desired_minimum_pips"])
        ),
        go_stop_envelope_source=(
          None if payload.get("go_stop_envelope_source") is None
          else str(payload["go_stop_envelope_source"])
        ),
        structure_timeframe=(
          None if payload.get("structure_timeframe") is None
          else str(payload["structure_timeframe"]).upper()
        ),
        structure_low=(
          None if payload.get("structure_low") is None
          else float(payload["structure_low"])
        ),
        structure_high=(
          None if payload.get("structure_high") is None
          else float(payload["structure_high"])
        ),
        structure_formed_at=(
          None if payload.get("structure_formed_at") is None
          else int(payload["structure_formed_at"])
        ),
        execution_model=str(payload.get("execution_model") or "zone"),
        execution_price=(
          None if payload.get("execution_price") is None
          else float(payload["execution_price"])
        ),
        execution_timeframe=(
          None if payload.get("execution_timeframe") is None
          else str(payload["execution_timeframe"]).upper()
        ),
        execution_projected_at=(
          None if payload.get("execution_projected_at") is None
          else int(payload["execution_projected_at"])
        ),
        execution_valid_until=(
          None if payload.get("execution_valid_until") is None
          else int(payload["execution_valid_until"])
        ),
        execution_proximity=(
          None if payload.get("execution_proximity") is None
          else float(payload["execution_proximity"])
        ),
        interaction_low=(
          None if payload.get("interaction_low") is None
          else float(payload["interaction_low"])
        ),
        interaction_high=(
          None if payload.get("interaction_high") is None
          else float(payload["interaction_high"])
        ),
        swing=payload["swing"] if isinstance(payload.get("swing"), dict) else None,
      )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
      return None
    return result if _valid_match(result) else None


def strategy_match_id(
  symbol: str,
  source_tf: str,
  event_ts: str,
  strategy: str,
  direction: str,
  entry_low: float,
  entry_high: float,
) -> str:
  """Stable per-detector-event identity for restart-safe idempotency."""
  digits = digits_for(symbol)
  raw = (
    f"v{STRATEGY_MATCH_VERSION}|{symbol.upper()}|{source_tf.upper()}|"
    f"{event_ts}|{strategy}|{direction.upper()}|"
    f"{price_token(entry_low, digits=digits)}|"
    f"{price_token(entry_high, digits=digits)}"
  )
  return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _identity_ok(match: StrategyMatch) -> bool:
  # A Go-origin match's identity is its Go opportunity id, verbatim
  # (app.autotrade.go_opportunity_policy.match_id_for). It is checked here, at
  # the same integrity boundary as legacy identities, rather than forcing Go
  # matches through the legacy structural-thesis hash.
  if GO_ORIGIN_TAG in match.tags:
    # A confirmed Go reaction has its OWN opportunity ID, separate from
    # its underlying canonical zone ID. The immutable Go opportunity tag
    # provides the match identity; structural_zone_id remains the actual
    # technical zone used by structural/risk policy. Require exactly one
    # provenance tag and reject inconsistent or missing IDs fail-closed.
    opportunity_ids = [
      tag.removeprefix("go_opportunity:")
      for tag in match.tags
      if tag.startswith("go_opportunity:")
    ]
    return (
      bool(match.structural_zone_id)
      and len(opportunity_ids) == 1
      and bool(opportunity_ids[0])
      and match.match_id == f"go_{opportunity_ids[0]}"
    )
  if match.reaction_id:
    return match.match_id == match.reaction_id
  if match.confluence_zone_id:
    return match.match_id == confluence_setup_id(
      match.confluence_zone_id,
      match.direction,
    )
  structural_id = match.structural_zone_id or match.zone_id or match.level_id
  if structural_id and match.structural_source:
    expected = structural_thesis_id(
      symbol=match.symbol,
      strategy=match.strategy,
      direction=match.direction,
      structural_source=match.structural_source,
      structural_id=structural_id,
      touch_bar_ts=str(match.touch_bar_ts or ""),
      confirmation_bar_ts=str(match.confirmation_bar_ts or ""),
    )
    if match.match_id == expected:
      return True
  return match.match_id == strategy_match_id(
    match.symbol,
    match.source_tf,
    match.event_ts,
    match.strategy,
    match.direction,
    match.entry_low,
    match.entry_high,
  )


def is_single_price_match(match: Any) -> bool:
  """True when the match declares the typed one-price execution (TL-LIVE-2). The declared model, not the strategy name, decides."""
  return (
    str(getattr(match, "execution_model", "zone") or "zone") == "single_price"
    and getattr(match, "execution_price", None) is not None
  )


def _valid_match(match: StrategyMatch) -> bool:
  if match.execution_model not in {"zone", "single_price"}:
    return False
  if match.execution_model == "single_price" and not (
    match.execution_price is not None
    and math.isfinite(match.execution_price)
    and match.execution_valid_until is not None
    and match.execution_projected_at is not None
    and match.execution_proximity is not None
    and match.entry_low == match.entry_high == match.execution_price
  ):
    return False
  numeric = (
    match.key_level,
    match.entry_low,
    match.entry_high,
    match.current_price,
    match.atr,
    match.structure_swing,
  )
  range_values = (match.range_low, match.range_high)
  scalp_fitted = (
    match.full_take_profit_pips is not None
    and match.full_take_profit_pips > 0
    and is_m1_scalp_match(match)
  )
  valid_range = (
    all(value is None for value in range_values)
    and match.range_id is None
    and (match.full_take_profit_pips is None or scalp_fitted)
  ) or (
    all(value is not None and math.isfinite(value) for value in range_values)
    and match.range_id is not None
    and match.range_low < match.range_high
    and match.full_take_profit_pips is not None
    and match.full_take_profit_pips > 0
  )
  identity_ok = _identity_ok(match)
  return (
    match.version == STRATEGY_MATCH_VERSION
    and bool(match.match_id)
    and bool(match.symbol)
    and bool(match.source_tf)
    and bool(match.strategy)
    and match.direction in {"BUY", "SELL"}
    and match.issued_at <= match.expires_at
    and match.entry_low <= match.entry_high
    and match.confluence >= 1
    and all(math.isfinite(value) for value in numeric)
    and match.atr > 0
    and bool(match.targets_pips)
    and all(value > 0 for value in match.targets_pips)
    and tuple(sorted(set(match.targets_pips))) == match.targets_pips
    and (
      match.target_price is None
      or math.isfinite(match.target_price)
    )
    and match.target_model in {"absolute", "fill_relative", "hybrid"}
    and match.target_reference_price in {
      "detection", "planned_entry", "broker_fill", "structural_level",
    }
    and (
      match.absolute_target_price is None
      or math.isfinite(match.absolute_target_price)
    )
    and match.tier in {"A", "B", "C"}
    and math.isfinite(match.risk_multiplier)
    and match.risk_multiplier >= 0
    and (
      match.quality_overall is None
      or (
        math.isfinite(match.quality_overall)
        and 0.0 <= match.quality_overall <= 1.0
      )
    )
    and (
      match.arbitration_status is None
      or match.arbitration_status in {"winner", "suppressed", "conflict_held", "uncontested"}
    )
    and (
      match.go_stop_envelope_floor_pips is None
      or (
        match.go_stop_envelope_floor_pips > 0
        and (match.go_stop_envelope_cap_pips or 0) >= match.go_stop_envelope_floor_pips
        and (match.go_stop_envelope_desired_minimum_pips or 0) >= match.go_stop_envelope_floor_pips
      )
    )
    and valid_range
    and identity_ok
  )
