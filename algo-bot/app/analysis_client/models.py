"""Strict decoder for the versioned Go Analysis Engine contracts."""

from __future__ import annotations

import json
import math
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from app.core.config_schema import FrozenConfigModel

OpportunityTopic = "analysis.opportunity.v1"
InvalidationTopic = "analysis.opportunity.invalidated.v1"
ArbitrationTopic = "analysis.opportunity.arbitration.v1"
ExpectedProducer = "apexvoid-analysis-engine"

ArbitrationStatuses = {"winner", "suppressed", "conflict_held", "uncontested"}
ArbitrationReasonCodes = {
  "uncontested",
  "ranked_single_direction",
  "opposite_direction_conflict",
  "not_in_play",
}


class AnalysisContractError(ValueError):
  """Raised when a record is not a valid semantic Analysis V1 event."""


FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]


class PriceLevel(FrozenConfigModel):
  price: FiniteFloat
  label: str | None = None


class EntryZone(FrozenConfigModel):
  low: FiniteFloat
  high: FiniteFloat

  @model_validator(mode="after")
  def validate_order(self):
    if self.low > self.high:
      raise ValueError("entry.low must be <= entry.high")
    return self


class ExecutionBlock(FrozenConfigModel):
  """TL-LIVE-2: how the opportunity is traded when it is not an entry zone (contracts/analysis/opportunity-v1.schema.json, ``execution``).

  ``model: single_price`` declares ONE executable price (Trendline only), read by the engine from the projected line using closed bars only. ``entry`` is then the
  technical interaction corridor, not a zone to trade. The price is valid until ``valid_until``; ``proximity`` is how far beyond it, against the trade, the live
  quote may be before the line counts as already passed and is never chased.
  """

  model: Literal["single_price"]
  price: FiniteFloat
  timeframe: Literal["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"]
  projected_at: int = Field(ge=0)
  valid_until: int = Field(ge=0)
  proximity: FiniteFloat = Field(ge=0)
  slope_per_bar: FiniteFloat

  @model_validator(mode="after")
  def validate_window(self):
    if self.valid_until <= self.projected_at:
      raise ValueError("execution.valid_until must be after execution.projected_at")
    return self


class Target(FrozenConfigModel):
  price: PriceLevel


class Evidence(FrozenConfigModel):
  code: str = Field(min_length=1)


class Quality(FrozenConfigModel):
  overall: FiniteFloat = Field(ge=0, le=1)
  components: dict[str, FiniteFloat] = Field(default_factory=dict)


class StopEnvelope(FrozenConfigModel):
  """Engine-owned stop-distance risk policy.

  desired_minimum_pips is a single-leg recommendation, not a final
  decision — see contracts/analysis/opportunity-v1.schema.json's own doc
  comment on this block for why a multi-leg group stop or a fixed-R:R
  instrument should use floor_pips as its minimum instead.
  """

  floor_pips: FiniteFloat = Field(gt=0)
  cap_pips: FiniteFloat = Field(gt=0)
  desired_minimum_pips: FiniteFloat = Field(gt=0)
  source: str = Field(min_length=1)

  @model_validator(mode="after")
  def validate_bounds(self):
    if self.cap_pips < self.floor_pips:
      raise ValueError("stop_envelope.cap_pips must be >= floor_pips")
    if self.desired_minimum_pips < self.floor_pips:
      raise ValueError("stop_envelope.desired_minimum_pips must be >= floor_pips")
    return self


class AlgorithmVersion(FrozenConfigModel):
  structure: str = Field(min_length=1)
  liquidity: str = Field(min_length=1)


class TechnicalBias(FrozenConfigModel):
  direction: Literal["BUY", "SELL"]
  layer: str = Field(min_length=1)


class HigherTimeframeBias(FrozenConfigModel):
  timeframe: Literal["M15", "H1", "H4"]
  direction: Literal["BUY", "SELL"]
  layer: str = Field(min_length=1)
  reference_time: int = Field(ge=0)


class ReactionConfirmation(FrozenConfigModel):
  zone_id: str = Field(min_length=1)
  touch_bar_time: int = Field(ge=0)
  confirmation_bar_time: int = Field(ge=0)
  reaction_type: Literal["rejection"]
  pattern: Literal[
    "wick_rejection", "rejection_choch", "strong_reclaim", "engulfing", "sweep_reclaim",
  ] | None = None

  @model_validator(mode="after")
  def validate_timing(self):
    if self.confirmation_bar_time < self.touch_bar_time:
      raise ValueError("reaction confirmation must not precede the zone touch")
    return self


class CandleRejectionEvidence(FrozenConfigModel):
  score: FiniteFloat = Field(ge=0, le=1)
  patterns: list[str] = Field(default_factory=list)
  wick_fraction: FiniteFloat = Field(ge=0, le=1)
  body_fraction: FiniteFloat = Field(ge=0, le=1)
  close_location: FiniteFloat = Field(ge=0, le=1)
  sweep: bool
  sweep_penetration_atr: FiniteFloat | None = Field(default=None, gt=0)
  reclaim: bool
  reclaim_depth_atr: FiniteFloat | None = Field(default=None, gt=0)


class CandleDisplacementEvidence(FrozenConfigModel):
  score: FiniteFloat = Field(ge=0, le=1)
  patterns: list[str] = Field(default_factory=list)
  body_atr: FiniteFloat = Field(ge=0)
  range_atr: FiniteFloat = Field(ge=0)
  body_dominance: FiniteFloat = Field(ge=0, le=1)
  close_location: FiniteFloat = Field(ge=0, le=1)
  reclaim: bool
  reclaim_depth_atr: FiniteFloat | None = Field(default=None, gt=0)
  engulfing: bool
  engulfing_quality: FiniteFloat | None = Field(default=None, ge=0, le=1)


class CandleSequenceEvidence(FrozenConfigModel):
  score: FiniteFloat = Field(ge=0, le=1)
  patterns: list[str] = Field(default_factory=list)
  bars: int = Field(ge=2, le=5)


class CandleIndecisionEvidence(FrozenConfigModel):
  doji: bool
  spinning_top: bool
  inside_bar: bool
  body_fraction: FiniteFloat = Field(ge=0, le=1)
  compression_score: FiniteFloat = Field(ge=0, le=1)


class CandleEvidence(FrozenConfigModel):
  """Additive Candle Confirmation V2 facts emitted by Go.

  These are descriptive technical evidence only.  Policy must not use this
  score as an execution or risk decision; strict decoding here merely keeps
  the producer/consumer contract aligned.
  """

  version: Literal[2]
  direction: Literal["BUY", "SELL"]
  rejection: CandleRejectionEvidence | None = None
  displacement: CandleDisplacementEvidence | None = None
  sequence: CandleSequenceEvidence | None = None
  indecision: CandleIndecisionEvidence | None = None
  base_score: FiniteFloat = Field(ge=0, le=1)
  synergy_bonus: FiniteFloat = Field(ge=0, le=0.12)
  final_score: FiniteFloat = Field(ge=0, le=1)
  primary_pattern: str | None = None
  all_patterns: list[str] = Field(default_factory=list)


class MADRange(FrozenConfigModel):
  """The accumulation range behind an AMD context (Go-owned)."""

  id: str = Field(min_length=1)
  kind: Literal["asia"]
  timeframe: str = Field(min_length=1)
  high: FiniteFloat
  low: FiniteFloat
  formed_from: int = Field(ge=0)
  sealed_at: int | None = Field(default=None, ge=0)
  bar_count: int = Field(ge=0)
  expected_bars: int = Field(ge=0)


class MADSequence(FrozenConfigModel):
  """The dated sweep -> reclaim -> expansion sequence of the range (Go-owned).

  A zero/absent event time means the event has not happened.
  """

  id: str = Field(min_length=1)
  status: Literal["partial", "complete", "invalidated", "stale"]
  stages: list[Literal["range", "sweep", "reclaim", "expansion"]]
  direction: Literal["BUY", "SELL"] | None = None
  sweep_side: Literal["high", "low"] | None = None
  swept_level: FiniteFloat | None = None
  sweep_at: int | None = Field(default=None, ge=0)
  reclaim_at: int | None = Field(default=None, ge=0)
  sweep_penetration_atr: FiniteFloat | None = None
  reclaim_depth_atr: FiniteFloat | None = None
  expansion_direction: Literal["BUY", "SELL"] | None = None
  expansion_basis: Literal["break_accepted", "displacement"] | None = None
  expansion_started_at: int | None = Field(default=None, ge=0)
  expansion_confirmed_at: int | None = Field(default=None, ge=0)
  expansion_strength: FiniteFloat | None = Field(default=None, ge=0, le=1)
  invalidation_reason: str | None = None
  note: str | None = None


class MADContext(FrozenConfigModel):
  """Go-owned MAD phase facts and soft affinity telemetry.

  The values are descriptive technical inputs only.  The Python consumer
  must never use them to rerun the retired detector or to bypass execution
  policy gates.
  """

  version: int = Field(ge=1)
  phase: str = Field(min_length=1)
  confidence: FiniteFloat = Field(ge=0, le=1)
  affinity: FiniteFloat = Field(ge=0, le=1)
  direction: str | None = None
  sweep_side: str | None = None
  reclaim: bool
  range_quality_atr: FiniteFloat | None = None
  break_distance_atr: FiniteFloat | None = None
  displacement_atr: FiniteFloat | None = None
  acceptance_closes: int | None = Field(default=None, ge=0)
  sweep_penetration_atr: FiniteFloat | None = None
  reclaim_depth_atr: FiniteFloat | None = None
  reason_code: str = Field(min_length=1)
  # Event-linked AMD context (Go mad v3). All optional: an older event omits them.
  # Go computes every one; Python records and reports them and never derives one.
  timeframe: str | None = None
  active: bool | None = None
  observed_at: int | None = Field(default=None, ge=0)
  range: MADRange | None = None
  sequence: MADSequence | None = None
  relation: Literal["aligned", "conflicting", "partial", "irrelevant", "unavailable"] | None = None
  relation_reasons: list[str] = Field(default_factory=list)
  evidence_ids: list[str] = Field(default_factory=list)


class ConfluenceFactors(FrozenConfigModel):
  """Named Go-owned inputs to the versioned technical confluence scorer."""

  htf_aligned: bool
  touches: int = Field(ge=0)
  wick_rejection: bool
  displacement_grade: bool
  session_context: bool
  structural_agreement: bool
  fib_touch: bool
  choch: bool


class FibonacciLevelProvenance(FrozenConfigModel):
  ratio: FiniteFloat
  price: FiniteFloat = Field(gt=0)
  kind: Literal["retracement", "extension"]
  distance_atr: FiniteFloat = Field(ge=0)


class LiquidityGrabProvenance(FrozenConfigModel):
  pool_id: str = Field(min_length=1)
  swept_at: int = Field(ge=0)
  reclaimed_at: int = Field(ge=0)


class ConfluenceContext(FrozenConfigModel):
  """Go-owned V1/V2 confluence facts; never a Python detector fallback."""

  version: Literal["v1", "v2"]
  selected_stars: int = Field(ge=1, le=3)
  v1_stars: int = Field(ge=1, le=3)
  v2_stars: int = Field(ge=1, le=3)
  v2_raw: FiniteFloat
  raw_factor_score: FiniteFloat
  zone_quality_score: FiniteFloat = Field(ge=0)
  mad_bonus: FiniteFloat = Field(ge=0)
  factors: ConfluenceFactors
  fib_level: FibonacciLevelProvenance | None = None
  grade_a_grab: LiquidityGrabProvenance | None = None


class SwingLevel(FrozenConfigModel):
  price: FiniteFloat
  label: str
  source: str
  frame: str


class SwingD1(FrozenConfigModel):
  bias: Literal["bullish", "bearish"]
  break_level: FiniteFloat
  break_time: int = Field(ge=0)
  protected: FiniteFloat
  range_low: FiniteFloat
  range_high: FiniteFloat
  pd: FiniteFloat = Field(ge=0, le=1)
  draw: SwingLevel | None = None


class SwingH4(FrozenConfigModel):
  low: FiniteFloat
  high: FiniteFloat
  proximal: FiniteFloat
  distal: FiniteFloat
  strength: str
  anchor_time: int = Field(ge=0)
  break_level: FiniteFloat
  break_time: int = Field(ge=0)


class SwingM30(FrozenConfigModel):
  touch_time: int = Field(ge=0)
  swept: bool
  swept_level: FiniteFloat | None = None
  sweep_source: str | None = None
  choch_level: FiniteFloat
  choch_time: int = Field(ge=0)
  choch_body_atr: FiniteFloat
  protected: FiniteFloat
  protected_time: int = Field(ge=0)
  zone_low: FiniteFloat
  zone_high: FiniteFloat
  zone_widened: bool


class SwingBand(FrozenConfigModel):
  low: FiniteFloat
  high: FiniteFloat


class SwingM5(FrozenConfigModel):
  touch_time: int = Field(ge=0)
  confirmation: Literal["rejection_choch", "wick_rejection", "strong_reclaim", "engulfing", "sweep_reclaim"]
  confirmation_time: int = Field(ge=0)
  level: FiniteFloat | None = None
  refined_entry: SwingBand | None = None


class SwingATR(FrozenConfigModel):
  d1: FiniteFloat = Field(gt=0)
  h4: FiniteFloat = Field(gt=0)
  m30: FiniteFloat = Field(gt=0)
  m5: FiniteFloat = Field(gt=0)


class SwingTarget(FrozenConfigModel):
  price: FiniteFloat = Field(gt=0)
  r: FiniteFloat
  label: str = Field(min_length=1)
  source: str
  frame: str


class SwingTargetCandidate(FrozenConfigModel):
  price: FiniteFloat
  r: FiniteFloat
  label: str
  source: str
  frame: str
  kept: bool
  reason: str


class SwingContext(FrozenConfigModel):
  """HTF swing plan (strategy htf_swing): the whole technical analysis behind one stage of a swing plan (Go-owned, PR-SW1).

  An executable stage rides on the opportunity (``technical_context.swing``); the armed, m30_setup and ended stages are read from the Redis document
  ``analysis:swing_stages:<SYMBOL>``. Descriptive: the narrative is written from these fields alone and nothing recomputes them.
  """

  stage: Literal["armed", "m30_setup", "executable", "ended"]
  direction: Literal["BUY", "SELL"]
  poi_id: str = Field(min_length=1)
  setup_id: str | None = None
  reason: str | None = None
  ended_at: int | None = None
  d1: SwingD1
  h4: SwingH4
  m30: SwingM30 | None = None
  m5: SwingM5 | None = None
  atr: SwingATR
  invalidation: FiniteFloat | None = Field(default=None, gt=0)
  stop: FiniteFloat | None = Field(default=None, gt=0)
  stop_pips: FiniteFloat | None = Field(default=None, gt=0)
  valid_until: int | None = Field(default=None, ge=0)
  targets: list[SwingTarget] = Field(default_factory=list)
  target_candidates: list[SwingTargetCandidate] = Field(default_factory=list)


class SwingEvent(FrozenConfigModel):
  """One funnel fact no stage records (an M5 touch or confirmation, a detector refusal), with its own identity so it is counted once."""

  kind: Literal["m5_touch", "m5_confirmed", "refused"]
  key: str = Field(min_length=1)
  reason: str | None = None
  at: int = Field(ge=0)


class SwingStagesDocument(FrozenConfigModel):
  """``analysis:swing_stages:<SYMBOL>``: every live and recently ended swing stage of one symbol, and the funnel events of the last day."""

  symbol: str
  generated_at: int = Field(ge=0)
  stages: list[SwingContext] = Field(default_factory=list)
  events: list[SwingEvent] = Field(default_factory=list)


class TechnicalContext(FrozenConfigModel):
  """Engine-owned policy inputs for the bar that made the setup actionable.

  Additive contract block. Absent => policy inputs are unavailable and the
  consumer must fail closed; it never substitutes a Python recomputation.
  """

  atr: FiniteFloat = Field(gt=0)
  reference_price: FiniteFloat = Field(gt=0)
  reference_time: int = Field(ge=0)
  bias: TechnicalBias | None = None
  higher_timeframes: list[HigherTimeframeBias] = Field(default_factory=list, max_length=3)
  confirmation: ReactionConfirmation | None = None
  candle_evidence: CandleEvidence | None = None
  mad: MADContext | None = None
  confluence: ConfluenceContext | None = None
  # HTF swing plan (htf_swing only): the whole technical analysis behind the executable swing opportunity.
  swing: SwingContext | None = None

  @model_validator(mode="after")
  def validate_higher_timeframes(self):
    if len({item.timeframe for item in self.higher_timeframes}) != len(self.higher_timeframes):
      raise ValueError("higher_timeframes must have distinct timeframe identifiers")
    return self


class ZoneSwing(FrozenConfigModel):
  """Why a supply or demand zone is a zone (Go-owned, SD-3): the classified swing, the base and the departure. Descriptive only."""

  zone_id: str = Field(min_length=1)
  major_swing_class: Literal["MAJOR", "INTERMEDIATE", "MINOR"]
  zone_strength: Literal["strong", "moderate", "weak"]
  swing_anchor_price: FiniteFloat
  proximal_price: FiniteFloat
  distal_price: FiniteFloat
  swing_confirmed_at: int = Field(ge=1)
  base_formed_at: int = Field(ge=1)
  departure_confirmed_at: int = Field(ge=1)
  base_candles: int = Field(ge=1)
  prominence_atr: FiniteFloat
  departure_atr: FiniteFloat
  efficiency: FiniteFloat
  external: bool
  shift: Literal["BOS", "CHoCH"] | None = None


class EntryPlanCandidate(FrozenConfigModel):
  kind: str = Field(min_length=1)
  price: FiniteFloat
  depth_fraction: FiniteFloat
  feasible: bool
  rejected: Literal["outside_zone", "band_below_minimum_width", "stop_beyond_cap", "no_target_room", "degenerate_risk", "band_unreachable"] | None = None


class EntryPlan(FrozenConfigModel):
  """The entry the Analysis Engine recommends for a supply or demand zone and how it was derived (Go-owned, SD-5).

  ``entry`` is the published band from ``price``. Algo Bot owns sizing, exposure and the ladder; it records this and never recomputes it.
  """

  model: Literal["zone_candidates_v1"]
  kind: Literal["proximal", "body_proximal", "midpoint", "deep", "stop_cap_fit", "room_fit"]
  price: FiniteFloat
  depth_fraction: FiniteFloat
  stop_pips: FiniteFloat = Field(ge=0)
  effective_risk: FiniteFloat = Field(gt=0)
  room_r: FiniteFloat = Field(ge=0)
  target: FiniteFloat
  target_label: str
  candidates: list[EntryPlanCandidate]


class StructureZone(FrozenConfigModel):
  """The structure behind a zone-family setup (supply, demand, order_block, fvg) on its own timeframe.

  Display only: ``low``/``high`` are the whole structure (the full fair value gap), not the execution band in ``entry``. ``formed_at`` is the
  open time of the bar that completed it (the third candle of a gap).
  """

  timeframe: Literal["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"]
  low: FiniteFloat
  high: FiniteFloat
  formed_at: int = Field(ge=0)
  # Present only for a supply or demand zone of the swing-anchored definition.
  swing: ZoneSwing | None = None

  @model_validator(mode="after")
  def validate_order(self):
    if self.low > self.high:
      raise ValueError("structure.low must be <= structure.high")
    return self


class AnalysisOpportunity(FrozenConfigModel):
  id: str = Field(min_length=1)
  strategy: str = Field(min_length=1)
  symbol: str = Field(min_length=1)
  timeframe: str | None = None
  # Typed provenance: the timeframe the structure was built on when it differs
  # from ``timeframe`` (an M15 zone reacted to on M5 bars); None otherwise.
  structure_timeframe: Literal["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"] | None = None
  # Optional display block (older events omit it): which structure the setup is, with its own bounds.
  structure: StructureZone | None = None
  direction: Literal["BUY", "SELL"]
  entry: EntryZone
  invalidation: PriceLevel
  targets: list[Target] = Field(min_length=1)
  evidence: list[Evidence] = Field(min_length=1)
  quality: Quality
  algorithm_version: AlgorithmVersion
  formed_at: int | None = Field(default=None, ge=0)
  created_at: int = Field(ge=0)
  expires_at: int = Field(ge=0)
  # Set only by Analysis Engine's post-bootstrap live-set backfill. This is
  # distinct from created_at: the technical observation stays historical,
  # while the current engine instance proves it still owns the candidate.
  recovered_at: int | None = Field(default=None, ge=0)
  technical_context: TechnicalContext | None = None
  stop_envelope: StopEnvelope | None = None
  # Present only for a one-price opportunity (see ExecutionBlock); absent means the entry zone is traded as a zone, exactly as before.
  execution: ExecutionBlock | None = None
  # Present only for a supply or demand setup whose entry the engine chose from candidate prices inside the zone; recorded, never recomputed.
  entry_plan: EntryPlan | None = None

  @model_validator(mode="after")
  def validate_trade_geometry(self):
    if self.expires_at < self.created_at:
      raise ValueError("expires_at must be >= created_at")
    if self.entry_plan is not None and not self.entry.low - 1e-9 <= self.entry_plan.price <= self.entry.high + 1e-9:
      raise ValueError("entry_plan.price must lie inside the published entry band")
    if self.structure is not None and self.structure.swing is not None:
      w = self.structure.swing
      if not self.structure.low - 1e-9 <= w.proximal_price <= self.structure.high + 1e-9 or not self.structure.low - 1e-9 <= w.distal_price <= self.structure.high + 1e-9:
        raise ValueError("structure.swing proximal and distal prices must be edges of the structure")
    if self.execution is not None:
      x = self.execution
      if not self.entry.low <= x.price <= self.entry.high:
        raise ValueError("execution.price must lie inside the interaction corridor (entry)")
      if x.projected_at <= self.created_at:
        raise ValueError("execution.projected_at must be after created_at (the price may use no later bar)")
      if x.valid_until > self.expires_at:
        raise ValueError("execution.valid_until must not be after expires_at")
      if (self.direction == "BUY" and x.price <= self.invalidation.price) or (self.direction == "SELL" and x.price >= self.invalidation.price):
        raise ValueError("execution.price must be on the entry side of the invalidation")
    if self.technical_context is not None and self.technical_context.reference_time > self.created_at:
      raise ValueError("technical_context.reference_time must be <= created_at (no look-ahead)")
    if self.technical_context is not None:
      bar_minutes = {"M1": 1, "M3": 3, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
      observed_minutes = bar_minutes.get(self.timeframe or "")
      if self.technical_context.higher_timeframes and observed_minutes is None:
        raise ValueError("timeframe is required when higher-timeframe context is present")
      observed_close = self.technical_context.reference_time + (observed_minutes or 0) * 60
      for higher in self.technical_context.higher_timeframes:
        if higher.reference_time + bar_minutes[higher.timeframe] * 60 > observed_close:
          raise ValueError("higher-timeframe candle must be closed at opportunity observation")
      confirmation = self.technical_context.confirmation
      if confirmation is not None and confirmation.confirmation_bar_time > self.technical_context.reference_time:
        raise ValueError("reaction confirmation must not follow the observed closed bar")
    if self.formed_at is not None and self.formed_at > self.created_at:
      raise ValueError("formed_at must be <= created_at")
    if self.direction == "BUY":
      if self.invalidation.price >= self.entry.low:
        raise ValueError("BUY invalidation must be below entry.low")
      if any(target.price.price <= self.entry.high for target in self.targets):
        raise ValueError("BUY targets must be above entry.high")
    else:
      if self.invalidation.price <= self.entry.high:
        raise ValueError("SELL invalidation must be above entry.high")
      if any(target.price.price >= self.entry.low for target in self.targets):
        raise ValueError("SELL targets must be below entry.low")
    return self


# Terminal reason codes the analysis engine publishes for an opportunity that RAN OUT rather than being broken by price: its own deadline, or the zone it rests on
# (the strategy that detects the zone no longer holds it). Any other reason is an invalidation. Both end the setup and cancel its unfilled plan.
GO_EXPIRY_REASONS = frozenset({"SETUP_EXPIRED", "ZONE_EXPIRED"})


class AnalysisOpportunityInvalidated(FrozenConfigModel):
  opportunity_id: str = Field(min_length=1)
  symbol: str = Field(min_length=1)
  strategy: str = Field(min_length=1)
  reason_code: str = Field(min_length=1)
  invalidated_at: int = Field(ge=0)


class AnalysisOpportunityArbitration(FrozenConfigModel):
  """Go's cross-strategy conflict-resolution decision for one opportunity.

  Republished whenever it changes, independent of the opportunity's own
  lifecycle (see contracts/analysis/opportunity-arbitration-v1.schema.json's
  own doc comment for why this is not a field on AnalysisOpportunity).
  """

  opportunity_id: str = Field(min_length=1)
  symbol: str = Field(min_length=1)
  status: str
  reason_code: str
  conflicting_with: list[str] = Field(default_factory=list)
  # Cross-strategy thesis correlation: present only when this
  # opportunity shares its real-world structural identity with at least
  # one other live candidate. See go_opportunity_policy's own handling for
  # how this replaces the Python-side ATR-bucket heuristic.
  thesis_id: str | None = None
  merged_with: list[str] = Field(default_factory=list)
  decided_at: int = Field(ge=0)

  @model_validator(mode="after")
  def validate_enums(self):
    if self.status not in ArbitrationStatuses:
      raise ValueError(f"unknown arbitration status {self.status!r}")
    if self.reason_code not in ArbitrationReasonCodes:
      raise ValueError(f"unknown arbitration reason_code {self.reason_code!r}")
    return self


class AnalysisEnvelopeBase(FrozenConfigModel):
  event_id: str = Field(min_length=1)
  event_type: str = Field(min_length=1)
  event_version: int = Field(ge=1)
  occurred_at: int = Field(ge=0)
  produced_at: int = Field(ge=0)
  producer: str = Field(min_length=1)
  correlation_id: str = Field(min_length=1)
  causation_id: str | None = None
  config_version: int | None = None
  config_fingerprint: str | None = None

  @model_validator(mode="after")
  def validate_envelope(self):
    if self.event_version != 1:
      raise ValueError("only event_version=1 is supported")
    if self.producer != ExpectedProducer:
      raise ValueError(f"unexpected producer {self.producer!r}")
    if self.produced_at < self.occurred_at:
      raise ValueError("produced_at must be >= occurred_at")
    return self


class OpportunityEnvelope(AnalysisEnvelopeBase):
  event_type: Literal[OpportunityTopic]
  payload: AnalysisOpportunity


class InvalidationEnvelope(AnalysisEnvelopeBase):
  event_type: Literal[InvalidationTopic]
  payload: AnalysisOpportunityInvalidated


class ArbitrationEnvelope(AnalysisEnvelopeBase):
  event_type: Literal[ArbitrationTopic]
  payload: AnalysisOpportunityArbitration


AnalysisEvent = OpportunityEnvelope | InvalidationEnvelope | ArbitrationEnvelope


def parse_analysis_event(topic: str, raw: bytes | str) -> AnalysisEvent:
  """Decode and semantically validate a Kafka record before it reaches policy."""
  if topic not in {OpportunityTopic, InvalidationTopic, ArbitrationTopic}:
    raise AnalysisContractError(f"unexpected analysis topic {topic!r}")
  try:
    decoded = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
  except (UnicodeDecodeError, json.JSONDecodeError) as exc:
    raise AnalysisContractError(f"invalid JSON: {exc.msg if hasattr(exc, 'msg') else exc}") from None
  if not isinstance(decoded, dict):
    raise AnalysisContractError("event envelope must be a JSON object")
  try:
    event: AnalysisEvent
    if topic == OpportunityTopic:
      event = OpportunityEnvelope.model_validate(decoded)
    elif topic == InvalidationTopic:
      event = InvalidationEnvelope.model_validate(decoded)
    else:
      event = ArbitrationEnvelope.model_validate(decoded)
  except ValidationError as exc:
    error = exc.errors(include_input=False, include_url=False)[0]
    location = ".".join(str(part) for part in error["loc"])
    raise AnalysisContractError(f"contract validation failed at {location}: {error['msg']}") from None
  if event.event_type != topic:
    raise AnalysisContractError("topic and envelope event_type must match")
  return event
