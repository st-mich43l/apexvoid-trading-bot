// Package opportunity holds the technical-opportunity domain: a Candidate
// is not a TradePlan (see docs/analysis-engine.md's "TradePlan
// ownership" — analysis-engine never publishes broker-ready position
// sizing). It is the pure, behavior-free result of a strategy's
// evaluation: what the setup is, where it is, why (evidence), and how
// good it looks by that strategy's own quality model.
//
// This package deliberately has NO dependency on internal/strategy — see
// docs/analysis-engine.md's "the one correction" for why:
// strategy.Strategy.Evaluate returns []opportunity.Candidate, so
// opportunity must sit below strategy in the dependency graph, not above
// it as the source architecture task's own §51 literally (and, per that
// same task's §21, inconsistently) orders it.
package opportunity

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/candle"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// StrategyID identifies which strategy produced a Candidate. Defined here
// (not in internal/strategy) because both opportunity.Candidate and
// strategy.Strategy need it, and opportunity must not import strategy —
// internal/strategy aliases this as its own StrategyID for callers that
// only ever see the strategy package.
type StrategyID string

// EntryZone is a simple price range — deliberately not named "Zone" and
// deliberately not internal/zone's richer Zone type (supply/demand
// geometry with lifecycle/mitigation state, a higher layer opportunity
// must not depend on). See docs/analysis-engine.md's naming
// note on this exact point.
type EntryZone struct {
	Low  float64
	High float64
}

// StructureZone is the structural band of a zone-family setup: the bounds of the
// structure itself (the whole fair value gap, supply or demand zone, order block),
// not the execution band the order is placed in, which may be clipped to the
// proximal edge or widened.
type StructureZone struct {
	// Timeframe is the timeframe the structure was found on; the execution
	// timeframe when the structure is not a higher-timeframe one.
	Timeframe market.Timeframe
	Low, High float64
	// FormedAt is the open time of the bar that completed the structure (the
	// third candle of a fair value gap), Unix seconds.
	FormedAt int64
	// Swing is the swing-anchored derivation of a supply or demand zone (SD-3): the major swing it was made at, the base and the departure, and how strong the
	// structure is. Nil for every other structure and for a zone of the legacy definition. Descriptive: nothing downstream gates on it.
	Swing *ZoneSwing
}

// ZoneSwing is why a supply or demand zone is a zone: a classified swing, the base it was made in and the departure that proved it. Every time is the OPEN time of
// a closed bar (Unix seconds); a swing is known when its right window has closed, the departure when its last bar has, and the zone is not touchable earlier.
type ZoneSwing struct {
	// ZoneID is the zone's identity (the same as Candidate.ZoneID).
	ZoneID string
	// Class is the swing's class (MAJOR, INTERMEDIATE, MINOR); Strength the zone's (strong, moderate, weak).
	Class    string
	Strength string
	// AnchorPrice is the swing's extreme (the high of a supply base, the low of a demand base); ProximalPrice the edge price meets first and DistalPrice the far
	// edge the structure is invalidated beyond. The structural range is Structure.Low..High.
	AnchorPrice   float64
	ProximalPrice float64
	DistalPrice   float64
	// SwingConfirmedAt is the earliest time the swing was knowable, BaseFormedAt the last base candle and DepartureConfirmedAt the departure leg's last bar.
	SwingConfirmedAt     int64
	BaseFormedAt         int64
	DepartureConfirmedAt int64
	BaseCandles          int
	// The measurements that earned the class, in ATR of the structure timeframe.
	ProminenceATR float64
	DepartureATR  float64
	Efficiency    float64
	External      bool
	// Shift is the structure break the departure made (BOS or CHoCH, "" without one).
	Shift string
}

// EntryPlan is the entry the Analysis Engine recommends for a supply or demand zone and how it was derived (SD-5): the candidate prices inside the zone that were
// evaluated, the one chosen (the shallowest feasible) and the facts it was judged on. Candidate.Entry is the published band from that price. Algo Bot owns sizing,
// exposure and the ladder; this is the technical interpretation.
type EntryPlan struct {
	// Model names the derivation (zone_candidates_v1).
	Model         string
	Kind          string
	Price         float64
	DepthFraction float64
	StopPips      float64
	// EffectiveRisk is the risk after the instrument stop floor, in price units; RoomR the distance to Target over it.
	EffectiveRisk float64
	RoomR         float64
	Target        float64
	TargetLabel   string
	Candidates    []EntryPlanCandidate
}

// EntryPlanCandidate is one evaluated price: whether it was feasible and, when not, the first constraint it failed.
type EntryPlanCandidate struct {
	Kind          string
	Price         float64
	DepthFraction float64
	Feasible      bool
	Rejected      string
}

// Evidence is one machine-readable fact backing a Candidate — per the
// source task's §25, avoid opaque free-text-only explanations inside the
// core engine (e.g. "major_structure_bearish", "m5_bos_down",
// "liquidity_high_swept", "fvg_present", "retest_confirmed",
// "key_level_rejected"). Human-readable summaries are generated
// downstream, not stored here.
type Evidence struct {
	Code string
}

// Target is one take-profit thesis for a Candidate — a price plus why.
type Target struct {
	Price market.PriceLevel
}

// StrategyQuality is strategy-specific, not universal (§26): Overall is a
// single comparable score, Components is that strategy's own named
// dimensions (e.g. Breakout Retest: "breakout_quality", "retest_quality",
// "structure_quality", "location_quality" — an iFVG strategy
// would use an entirely different set). No shared scoring formula is
// imposed here.
type StrategyQuality struct {
	Overall    float64
	Components map[string]float64
}

// AnalysisProvenance records the analytical versions used to establish a
// Candidate. Configuration provenance belongs in the Kafka envelope when S9
// publishes the lifecycle event; it remains here too so replay and a future
// journal can retain the complete technical fact without importing transport.
type AnalysisProvenance struct {
	StructureVersion  string
	LiquidityVersion  string
	ZoneVersion       string
	ConfigVersion     int
	ConfigFingerprint string
}

// Identity contains only setup-defining fields a strategy can use to create a
// deterministic opportunity ID. SetupKey is strategy-owned: it should be a
// stable canonical fact reference (for example an origin swing/zone pair),
// never an event ID or a candle's evaluation timestamp.
type Identity struct {
	Strategy        StrategyID
	StrategyVersion string
	Symbol          market.Symbol
	Direction       market.Direction
	SetupKey        string
}

// DeterministicID returns a stable, opaque opportunity ID for one semantic
// setup. Kafka event IDs are deliberately not included: the same opportunity
// can yield one created event and, later, one terminal event.
func DeterministicID(identity Identity) (string, error) {
	if identity.Strategy == "" || identity.StrategyVersion == "" || identity.Symbol == "" || !identity.Direction.IsValid() || identity.SetupKey == "" {
		return "", fmt.Errorf("opportunity: deterministic identity requires strategy, strategy version, symbol, direction, and setup key")
	}
	canonical := "opportunity/v1\x00" + string(identity.Strategy) + "\x00" + identity.StrategyVersion + "\x00" + string(identity.Symbol) + "\x00" + string(identity.Direction) + "\x00" + identity.SetupKey
	sum := sha256.Sum256([]byte(canonical))
	return "opp_" + hex.EncodeToString(sum[:]), nil
}

// ReactionConfirmation identifies the actual causal zone touch and later (or
// same-bar) closed-bar rejection. Resting-zone candidates leave it absent.
// A confirmed reaction receives a separate deterministic opportunity ID.
type ReactionConfirmation struct {
	ZoneID              string
	TouchBarTime        int64
	ConfirmationBarTime int64
	ReactionType        string
	// Pattern names which legacy confirmation pattern produced the
	// reaction (wick_rejection, rejection_choch, strong_reclaim,
	// engulfing, sweep_reclaim). Empty for the older strict
	// close-outside-the-zone confirmation, which has no named pattern.
	Pattern string
}

// ReactionPatterns are the confirmation patterns a reaction may carry.
var ReactionPatterns = map[string]bool{
	"wick_rejection": true, "rejection_choch": true, "strong_reclaim": true,
	"engulfing": true, "sweep_reclaim": true,
}

// TechnicalContext is the engine-owned technical facts an execution policy
// needs to evaluate a Candidate without re-running any detector or recomputing
// ATR from raw OHLC. Strategies never set it: SymbolWorker assigns it at
// the same observation boundary as ObservedTimeframe, from the exact closed bar
// that first made the setup actionable, so every value is causal at that bar.
//
// It deliberately carries no quote/spread (a live, executable-price concern the
// policy layer owns) or account fact. Confluence is included only as a named
// technical scoring result copied from the engine; it is not a universal
// execution decision and does not replace a strategy's own Quality.
// HigherTimeframeBias is a confirmed structural read from the named closed
// higher-timeframe candle; it is not the entry timeframe's bias or a guess.
type HigherTimeframeBias struct {
	Timeframe     market.Timeframe
	Direction     market.Direction
	Layer         string
	ReferenceTime int64
}

// MADContext is the engine-owned MAD/Asia phase snapshot used by the legacy
// detector's soft-confluence path. It carries technical facts only; it is
// never an execution gate and contains no quote, account, or sizing input.
type MADContext struct {
	Version             int
	Phase               string
	Confidence          float64
	Affinity            float64
	Direction           string
	SweepSide           string
	Reclaim             bool
	RangeQualityATR     *float64
	BreakDistanceATR    *float64
	DisplacementATR     *float64
	AcceptanceCloses    *int
	SweepPenetrationATR *float64
	ReclaimDepthATR     *float64
	ReasonCode          string

	// The fields below are the event-linked AMD context (mad v3). They are all
	// optional and descriptive: nothing downstream gates, sizes or ranks on them.
	// Timeframe is the observed timeframe whose closed bars measured the context.
	Timeframe string
	// Active is false when the evidence is stale, invalidated or unavailable: the
	// facts stay for audit but are not current.
	Active     bool
	ObservedAt int64
	Range      *MADRange
	Sequence   *MADSequence
	// Relation is the setup-specific read (aligned, conflicting, partial,
	// irrelevant, unavailable) with its reason codes; EvidenceIDs name what was read.
	Relation        string
	RelationReasons []string
	EvidenceIDs     []string
}

// MADRange is the accumulation range behind the context: its identity (the same on
// every timeframe), source timeframe, boundaries, formation window and quality.
type MADRange struct {
	ID           string
	Kind         string
	Timeframe    string
	High         float64
	Low          float64
	FormedFrom   int64
	SealedAt     int64
	BarCount     int
	ExpectedBars int
}

// MADSequence is the dated sweep -> reclaim -> expansion sequence of the range.
// Zero event times mean the event has not happened; a missing stage is never filled in.
type MADSequence struct {
	ID                   string
	Status               string
	Stages               []string
	Direction            string
	SweepSide            string
	SweptLevel           float64
	SweepAt              int64
	ReclaimAt            int64
	SweepPenetrationATR  float64
	ReclaimDepthATR      float64
	ExpansionDirection   string
	ExpansionBasis       string
	ExpansionStartedAt   int64
	ExpansionConfirmedAt int64
	ExpansionStrength    float64
	InvalidationReason   string
	Note                 string
}

// ConfluenceFactors are the named technical inputs used by the versioned
// Python confluence scorer. They are facts, not execution gates. Touches is
// retained as a count because the scorer caps its contribution at three.
type ConfluenceFactors struct {
	HTFAligned          bool
	Touches             int
	WickRejection       bool
	DisplacementGrade   bool
	SessionContext      bool
	StructuralAgreement bool
	FibTouch            bool
	CHoCH               bool
}

// FibonacciLevelProvenance identifies the exact canonical ladder point that
// produced FibTouch. A boolean alone was insufficient for replay/parity work.
type FibonacciLevelProvenance struct {
	Ratio       float64
	Price       float64
	Kind        string
	DistanceATR float64
}

// LiquidityGrabProvenance identifies the canonical pool swept and reclaimed
// by the confirmation bar used for the Grade-A zone-quality bonus. Go's pool
// identity replaces the deleted Python Grab object's process-local index.
type LiquidityGrabProvenance struct {
	PoolID      string
	SweptAt     int64
	ReclaimedAt int64
}

// ConfluenceContext is the engine-owned result of the V1/V2 technical
// confluence calculation. The selected stars are the configured scorer's
// value; both versions and the raw components remain available for replay,
// cards, and parity diagnostics.
type ConfluenceContext struct {
	Version          string
	SelectedStars    int
	V1Stars          int
	V2Stars          int
	V2Raw            float64
	RawFactorScore   float64
	ZoneQualityScore float64
	MADBonus         float64
	Factors          ConfluenceFactors
	FibLevel         *FibonacciLevelProvenance
	GradeAGrab       *LiquidityGrabProvenance
}

type TechnicalContext struct {
	// ATR is the canonical ATR of ObservedTimeframe as of the observed bar.
	ATR float64
	// ReferencePrice is the close of that bar. It is a technical reference for
	// geometry, not an executable price.
	ReferencePrice float64
	// ReferenceTime is that bar's open time, Unix seconds.
	ReferenceTime int64
	// Bias is the engine's structural bias as of that bar (primary-timeframe
	// derived, see internal/context.DeriveBias). Absent (zero) when the
	// engine has no confirmed bias — never a guessed neutral.
	BiasDirection market.Direction
	BiasLayer     string
	// HigherTimeframes is ordered H1, H4, M15; each entry is read only after its
	// own bar has closed and is fresh at the opportunity's observation bar.
	HigherTimeframes []HigherTimeframeBias
	Confirmation     *ReactionConfirmation
	// CandleEvidence is additive descriptive evidence from the same closed
	// observation bar. It never gates a candidate or changes execution risk.
	CandleEvidence *candle.Evidence
	// MAD is additive soft-confluence telemetry from the engine's canonical
	// primary-timeframe phase snapshot. A nil value means no phase snapshot was
	// available; it never licenses a consumer to recompute Python detectors.
	MAD *MADContext
	// Confluence is the engine's named factor/V1/V2 technical score. It is
	// optional for compatibility with retained older events.
	Confluence *ConfluenceContext
}

// ExecutionModel says how an opportunity is traded: as an entry ZONE (the default: the entry band is where orders are laid, a ladder on XAU) or at ONE
// price (SinglePrice). It is a typed contract, never inferred from the strategy's name.
type ExecutionModel string

const (
	ExecutionZone        ExecutionModel = "zone"
	ExecutionSinglePrice ExecutionModel = "single_price"
)

// SinglePriceStrategies are the strategies the owner has approved to declare ExecutionSinglePrice (TL-LIVE-2: Trendline). Declaring it from any other strategy is a
// contract violation, so the model can never become a way around the entry-zone rules.
var SinglePriceStrategies = map[StrategyID]bool{"trendline": true}

// SinglePriceExecution is the executable entry of a ONE-PRICE opportunity, kept apart from Candidate.Entry, which stays the technical interaction corridor
// (where a touch is detected). The price is read from the projected line and is valid only for a bounded time: a projected line moves with every bar, so an old
// static price must not stay executable after the line has materially moved.
//
//	Price        the line's projected value at ProjectedAt, computed only from closed bars (the opportunity's own observation bar and earlier).
//	Timeframe    the timeframe whose bars the line lives on and the projection step is measured in.
//	ProjectedAt  Unix seconds: the open of the bar after the observation bar, the first instant an order resting at Price is meaningful.
//	ValidUntil   Unix seconds: the entry is stale from here on (the opportunity expires, an unfilled order is withdrawn). It is never later than ExpiresAt.
//	Proximity    price units: how far beyond Price (against the trade) the live quote may be before the line is treated as already passed, never chased.
//	SlopePerBar  price units the line moves per bar (signed), the fact the validity window was bounded with.
type SinglePriceExecution struct {
	Price       float64
	Timeframe   market.Timeframe
	ProjectedAt int64
	ValidUntil  int64
	Proximity   float64
	SlopePerBar float64
}

// Candidate is one strategy's technical opportunity, as of the source
// task's §24.
type Candidate struct {
	ID              string
	Strategy        StrategyID
	StrategyVersion string
	Symbol          market.Symbol
	// ObservedTimeframe is the closed-bar event that first made this setup
	// actionable. Strategies leave it empty; SymbolWorker assigns it at the
	// observation boundary so multi-timeframe evaluations remain auditable.
	ObservedTimeframe market.Timeframe
	// StructureTimeframe is the timeframe the structure behind the setup was
	// built on when it is not the observation timeframe (an M15 zone reacted to
	// on M5 bars). Empty means the setup's structure is on ObservedTimeframe. It
	// is typed provenance, so execution policy can contain a higher-timeframe
	// extension without parsing evidence strings.
	StructureTimeframe market.Timeframe
	// Structure is the structure behind a zone-family setup (supply, demand,
	// order block, fair value gap) as drawn on its own timeframe, so a consumer can
	// show which structure it is. Display only: no policy, identity or statistic
	// reads it. Nil for every other strategy and for a setup with no zone.
	Structure *StructureZone

	Direction market.Direction

	// StructuralID is the strategy's own persistent identity for the
	// underlying technical object (a zone.Zone.ID, keylevel.Level.ID,
	// liquidity.Pool.ID, or an equivalent stable anchor) — the same real
	// identity DeterministicID's SetupKey hashes into ID, retained here in
	// recoverable form so a consumer (e.g. internal/arbitration's thesis
	// correlation) can tell whether two different Candidates are the same
	// real-world technical object without re-deriving an approximate
	// bucket from price geometry. Empty when a strategy has no such
	// persistent object to offer (never fabricated).
	StructuralID string
	// ZoneID is the identity of the zone this setup rests on, set only by a strategy that reports that zone's lifecycle (ZoneLiveness): while the zone stands
	// the setup may stand, and when the strategy judges the zone terminal the Book retires every live opportunity carrying its ID (Book.RetireByZones). Empty
	// for every setup that rests on no zone, which no zone verdict ever touches. The zone's timeframe is StructureTimeframe (ObservedTimeframe when empty).
	ZoneID string

	Entry        EntryZone
	Invalidation market.PriceLevel
	Targets      []Target

	Evidence []Evidence
	Quality  StrategyQuality

	// FormedAt is when the underlying technical primitive formed. CreatedAt
	// is when this opportunity was first actionable and observed by the
	// strategy engine. They are intentionally distinct event semantics.
	FormedAt  int64
	CreatedAt int64
	// ExpiresAt is strategy-owned technical expiry, not Algo Bot's execution
	// maximum age. It is an absolute Unix-second deadline.
	ExpiresAt int64

	Provenance AnalysisProvenance

	// Technical is nil until SymbolWorker attaches it; a nil value means the
	// consumer must treat the policy inputs as unavailable (fail closed).
	Technical *TechnicalContext
	// Reaction is assigned by a strategy ONLY when its own confirmed thesis
	// is observed; worker copies it into technical context at publication.
	Reaction *ReactionConfirmation
	// DetectorConfluence is the strategy's own authoritative confluence when
	// its decision is the frozen detector contract's (the detector itself
	// scores and gates on it). SymbolWorker keeps it as the published
	// technical confluence instead of re-deriving one from the V2 zone book.
	DetectorConfluence *ConfluenceContext
	// StopEnvelope is nil until SymbolWorker attaches it (Phase 4) — the
	// technical stop-distance floor/cap this strategy family's own risk
	// policy allows, computed from this candidate's own target geometry.
	// A nil value means the consumer must fail closed the same way a nil
	// Technical does; it is never fabricated from a hardcoded default.
	StopEnvelope *StopEnvelope
	// EntryPlan is non-nil only for a supply or demand setup whose entry the engine chose from candidate prices inside the zone (SD-5).
	EntryPlan *EntryPlan
	// Execution is non-nil only for a ONE-PRICE opportunity (ExecutionSinglePrice); nil means the entry zone is traded as a zone. See SinglePriceExecution.
	Execution *SinglePriceExecution
	// Swing is the technical analysis of a htf_swing opportunity (D1 bias, H4 POI, M30 trigger, M5 confirmation, targets); nil for every other strategy.
	Swing *SwingContext
}

// ExecutionModel is the typed model of this candidate.
func (c Candidate) ExecutionModel() ExecutionModel {
	if c.Execution != nil {
		return ExecutionSinglePrice
	}
	return ExecutionZone
}

// StopEnvelope is the technical stop-distance bounds for one candidate —
// engine-owned so algo-bot's execution policy never re-derives a
// per-strategy-family pip floor/cap from its own taxonomy lookup (source:
// the same execution.reaction/range/trend/scalping config algo-bot itself
// reads, ctrader-engine shares execution.trend.stop_max_pips already).
// Deliberately raw facts, not a final decision: DesiredMinimumPips is the
// single-leg "pin near this instance's own target" recommendation: a
// multi-leg group stop or a fixed-R:R instrument should use FloorPips as
// its minimum instead — that choice depends on execution-time context
// (how many legs, which instrument's targeting mode) StopEnvelope
// deliberately does not know, matching Candidate's own "no quote/
// spread/account" boundary.
type StopEnvelope struct {
	FloorPips          float64
	CapPips            float64
	DesiredMinimumPips float64
	Source             string
}

// Validate verifies the lifecycle-relevant, transport-neutral Candidate
// contract. Strategy-specific setup rules remain inside the strategy package.
func (c Candidate) Validate() error {
	if c.ID == "" {
		return fmt.Errorf("opportunity: candidate ID is required")
	}
	if c.Strategy == "" || c.StrategyVersion == "" {
		return fmt.Errorf("opportunity: candidate strategy and strategy version are required")
	}
	if c.Symbol == "" || !c.Direction.IsValid() {
		return fmt.Errorf("opportunity: candidate symbol and BUY/SELL direction are required")
	}
	if c.ObservedTimeframe != "" {
		if _, ok := c.ObservedTimeframe.Minutes(); !ok {
			return fmt.Errorf("opportunity: observed timeframe is invalid")
		}
	}
	if c.StructureTimeframe != "" {
		if _, ok := c.StructureTimeframe.Minutes(); !ok {
			return fmt.Errorf("opportunity: structure timeframe is invalid")
		}
	}
	if c.Structure != nil {
		if _, ok := c.Structure.Timeframe.Minutes(); !ok {
			return fmt.Errorf("opportunity: structure zone timeframe is invalid")
		}
		if !finite(c.Structure.Low) || !finite(c.Structure.High) || c.Structure.Low > c.Structure.High {
			return fmt.Errorf("opportunity: structure zone must be a finite low-to-high range")
		}
	}
	if !finite(c.Entry.Low) || !finite(c.Entry.High) || c.Entry.Low > c.Entry.High {
		return fmt.Errorf("opportunity: entry must be a finite low-to-high range")
	}
	// Algo Bot rejects a zero-width band (degenerate_entry_band) and the
	// analysis.opportunity.v1 consumer contract requires the geometry below;
	// enforcing both here means a strategy defect drops the candidate at the
	// source instead of publishing an event every consumer must reject.
	if c.Entry.Low == c.Entry.High {
		return fmt.Errorf("opportunity: entry band must have positive width")
	}
	if !finite(float64(c.Invalidation.Price)) {
		return fmt.Errorf("opportunity: invalidation price must be finite")
	}
	if len(c.Targets) == 0 || len(c.Evidence) == 0 {
		return fmt.Errorf("opportunity: at least one technical target and evidence fact are required")
	}
	for _, target := range c.Targets {
		if !finite(float64(target.Price.Price)) {
			return fmt.Errorf("opportunity: target prices must be finite")
		}
	}
	invalidation := float64(c.Invalidation.Price)
	switch c.Direction {
	case market.Buy:
		if invalidation >= c.Entry.Low {
			return fmt.Errorf("opportunity: BUY invalidation must be below entry.low")
		}
		for _, target := range c.Targets {
			if float64(target.Price.Price) <= c.Entry.High {
				return fmt.Errorf("opportunity: BUY targets must be above entry.high")
			}
		}
	case market.Sell:
		if invalidation <= c.Entry.High {
			return fmt.Errorf("opportunity: SELL invalidation must be above entry.high")
		}
		for _, target := range c.Targets {
			if float64(target.Price.Price) >= c.Entry.Low {
				return fmt.Errorf("opportunity: SELL targets must be below entry.low")
			}
		}
	}
	for _, evidence := range c.Evidence {
		if evidence.Code == "" {
			return fmt.Errorf("opportunity: evidence codes must be non-empty")
		}
	}
	if c.FormedAt < 0 || c.CreatedAt < 0 {
		return fmt.Errorf("opportunity: formation and creation times must be non-negative")
	}
	if c.FormedAt > c.CreatedAt {
		return fmt.Errorf("opportunity: formation must not follow creation")
	}
	if c.ExpiresAt <= c.CreatedAt {
		return fmt.Errorf("opportunity: expiry must be after creation")
	}
	if !finite(c.Quality.Overall) {
		return fmt.Errorf("opportunity: quality must be finite")
	}
	for name, value := range c.Quality.Components {
		if name == "" || !finite(value) {
			return fmt.Errorf("opportunity: quality components need non-empty names and finite values")
		}
	}
	if c.Reaction != nil {
		r := c.Reaction
		if r.ZoneID == "" || r.ReactionType != "rejection" || (r.Pattern != "" && !ReactionPatterns[r.Pattern]) || r.TouchBarTime < 0 || r.ConfirmationBarTime < r.TouchBarTime || r.ConfirmationBarTime > c.CreatedAt {
			return fmt.Errorf("opportunity: confirmed reaction needs a causal touch and closed confirmation bar")
		}
	}
	if c.Technical != nil {
		t := c.Technical
		if !finite(t.ATR) || t.ATR <= 0 || !finite(t.ReferencePrice) || t.ReferencePrice <= 0 || t.ReferenceTime < 0 {
			return fmt.Errorf("opportunity: technical context needs finite positive ATR and reference price")
		}
		if t.BiasDirection != "" && !t.BiasDirection.IsValid() {
			return fmt.Errorf("opportunity: technical bias direction must be BUY or SELL when present")
		}
		if t.Confluence != nil {
			if t.Confluence.Version != "v1" && t.Confluence.Version != "v2" {
				return fmt.Errorf("opportunity: confluence scoring version must be v1 or v2")
			}
			if t.Confluence.SelectedStars < 1 || t.Confluence.SelectedStars > 3 || t.Confluence.V1Stars < 1 || t.Confluence.V1Stars > 3 || t.Confluence.V2Stars < 1 || t.Confluence.V2Stars > 3 || t.Confluence.Factors.Touches < 0 || !finite(t.Confluence.V2Raw) || !finite(t.Confluence.RawFactorScore) || !finite(t.Confluence.ZoneQualityScore) || !finite(t.Confluence.MADBonus) || t.Confluence.MADBonus < 0 {
				return fmt.Errorf("opportunity: confluence facts are invalid")
			}
		}
		seen := make(map[market.Timeframe]bool, len(t.HigherTimeframes))
		for _, higher := range t.HigherTimeframes {
			if higher.Timeframe != market.M15 && higher.Timeframe != market.H1 && higher.Timeframe != market.H4 {
				return fmt.Errorf("opportunity: higher timeframe must be M15, H1 or H4")
			}
			if seen[higher.Timeframe] || !higher.Direction.IsValid() || higher.Layer == "" || higher.ReferenceTime < 0 || higher.ReferenceTime > c.CreatedAt {
				return fmt.Errorf("opportunity: higher timeframe needs distinct causal confirmed structure")
			}
			seen[higher.Timeframe] = true
		}
	}
	if c.Provenance.StructureVersion == "" || c.Provenance.LiquidityVersion == "" || c.Provenance.ZoneVersion == "" || c.Provenance.ConfigVersion <= 0 || c.Provenance.ConfigFingerprint == "" {
		return fmt.Errorf("opportunity: complete analytical and configuration provenance is required")
	}
	if c.Execution != nil {
		if err := c.validateSinglePrice(); err != nil {
			return err
		}
	}
	if err := c.validateZoneDerivation(); err != nil {
		return err
	}
	if c.Swing != nil {
		if err := c.Swing.validateExecutable(c); err != nil {
			return err
		}
	}
	if c.StopEnvelope != nil {
		e := c.StopEnvelope
		if !finite(e.FloorPips) || !finite(e.CapPips) || !finite(e.DesiredMinimumPips) || e.FloorPips <= 0 || e.CapPips < e.FloorPips || e.DesiredMinimumPips < e.FloorPips || e.Source == "" {
			return fmt.Errorf("opportunity: stop envelope needs a positive floor, a cap at or above the floor, and a desired minimum at or above the floor")
		}
	}
	return nil
}

// validateSinglePrice is the contract of a one-price opportunity: an approved strategy, a finite price inside the interaction corridor and on the right side of
// the invalidation and the targets, a projection that is of the future (after the observation, so it uses no later bar), and a validity window that ends inside the
// opportunity's own life.
func (c Candidate) validateSinglePrice() error {
	x := c.Execution
	if !SinglePriceStrategies[c.Strategy] {
		return fmt.Errorf("opportunity: strategy %q may not declare a single-price execution", c.Strategy)
	}
	if !finite(x.Price) || !finite(x.Proximity) || x.Proximity < 0 || !finite(x.SlopePerBar) {
		return fmt.Errorf("opportunity: single-price execution needs a finite price, proximity and slope")
	}
	if _, ok := x.Timeframe.Minutes(); !ok {
		return fmt.Errorf("opportunity: single-price execution timeframe is invalid")
	}
	if x.Price < c.Entry.Low || x.Price > c.Entry.High {
		return fmt.Errorf("opportunity: single-price execution price must lie inside the interaction corridor")
	}
	invalidation := float64(c.Invalidation.Price)
	if c.Direction == market.Buy && !(x.Price > invalidation) || c.Direction == market.Sell && !(x.Price < invalidation) {
		return fmt.Errorf("opportunity: single-price execution price must be on the entry side of the invalidation")
	}
	if x.ProjectedAt <= c.CreatedAt {
		return fmt.Errorf("opportunity: single-price execution must be projected for a bar after the observation")
	}
	if x.ValidUntil <= x.ProjectedAt || x.ValidUntil > c.ExpiresAt {
		return fmt.Errorf("opportunity: single-price execution must be valid after its projection and no later than the opportunity expires")
	}
	return nil
}

// AtFirstObservation converts a strategy's formation-anchored candidate into
// an actionable opportunity observed on a closed bar. The strategy-owned TTL
// is preserved, while the earlier technical timestamp remains available as
// FormedAt for provenance and audit.
func AtFirstObservation(candidate Candidate, observedAt int64) (Candidate, error) {
	if observedAt < 0 {
		return Candidate{}, fmt.Errorf("opportunity: first observation time must be non-negative")
	}
	ttl := candidate.ExpiresAt - candidate.CreatedAt
	if ttl <= 0 {
		return Candidate{}, fmt.Errorf("opportunity: strategy expiry window must be positive")
	}
	if candidate.FormedAt == 0 {
		candidate.FormedAt = candidate.CreatedAt
	}
	if candidate.FormedAt > observedAt {
		candidate.FormedAt = observedAt
	}
	candidate.CreatedAt = observedAt
	candidate.ExpiresAt = observedAt + ttl
	if candidate.Execution != nil && candidate.Execution.ValidUntil < candidate.ExpiresAt {
		// A projected entry is stale from ValidUntil: the opportunity ends there (an unfilled order is withdrawn), however long the strategy's own TTL is.
		candidate.ExpiresAt = candidate.Execution.ValidUntil
	}
	return candidate, candidate.Validate()
}

func finite(v float64) bool { return !math.IsNaN(v) && !math.IsInf(v, 0) }

func cloneCandidate(c Candidate) Candidate {
	clone := c
	clone.Targets = append([]Target(nil), c.Targets...)
	clone.Evidence = append([]Evidence(nil), c.Evidence...)
	if c.Reaction != nil {
		reaction := *c.Reaction
		clone.Reaction = &reaction
	}
	if c.Structure != nil {
		structure := *c.Structure
		if c.Structure.Swing != nil {
			swing := *c.Structure.Swing
			structure.Swing = &swing
		}
		clone.Structure = &structure
	}
	if c.EntryPlan != nil {
		plan := *c.EntryPlan
		plan.Candidates = append([]EntryPlanCandidate(nil), c.EntryPlan.Candidates...)
		clone.EntryPlan = &plan
	}
	clone.Swing = c.Swing.Clone()
	if c.Technical != nil {
		technical := *c.Technical
		technical.HigherTimeframes = append([]HigherTimeframeBias(nil), c.Technical.HigherTimeframes...)
		if c.Technical.Confirmation != nil {
			confirmation := *c.Technical.Confirmation
			technical.Confirmation = &confirmation
		}
		if c.Technical.CandleEvidence != nil {
			evidence := *c.Technical.CandleEvidence
			evidence.AllPatterns = append([]string(nil), c.Technical.CandleEvidence.AllPatterns...)
			technical.CandleEvidence = &evidence
		}
		if c.Technical.MAD != nil {
			mad := *c.Technical.MAD
			mad.RangeQualityATR = cloneFloat(c.Technical.MAD.RangeQualityATR)
			mad.BreakDistanceATR = cloneFloat(c.Technical.MAD.BreakDistanceATR)
			mad.DisplacementATR = cloneFloat(c.Technical.MAD.DisplacementATR)
			mad.SweepPenetrationATR = cloneFloat(c.Technical.MAD.SweepPenetrationATR)
			mad.ReclaimDepthATR = cloneFloat(c.Technical.MAD.ReclaimDepthATR)
			mad.AcceptanceCloses = cloneInt(c.Technical.MAD.AcceptanceCloses)
			if c.Technical.MAD.Range != nil {
				rng := *c.Technical.MAD.Range
				mad.Range = &rng
			}
			if c.Technical.MAD.Sequence != nil {
				seq := *c.Technical.MAD.Sequence
				seq.Stages = append([]string(nil), seq.Stages...)
				mad.Sequence = &seq
			}
			mad.RelationReasons = append([]string(nil), mad.RelationReasons...)
			mad.EvidenceIDs = append([]string(nil), mad.EvidenceIDs...)
			technical.MAD = &mad
		}
		if c.Technical.Confluence != nil {
			confluence := *c.Technical.Confluence
			technical.Confluence = &confluence
		}
		clone.Technical = &technical
	}
	if c.Quality.Components != nil {
		clone.Quality.Components = make(map[string]float64, len(c.Quality.Components))
		for name, value := range c.Quality.Components {
			clone.Quality.Components[name] = value
		}
	}
	if c.StopEnvelope != nil {
		envelope := *c.StopEnvelope
		clone.StopEnvelope = &envelope
	}
	return clone
}

func cloneFloat(value *float64) *float64 {
	if value == nil {
		return nil
	}
	copy := *value
	return &copy
}

func cloneInt(value *int) *int {
	if value == nil {
		return nil
	}
	copy := *value
	return &copy
}

// validateZoneDerivation checks the optional swing and entry-plan blocks: a block that is present must be coherent with the geometry it describes, so a defect in a
// strategy drops the candidate at the source instead of publishing an event every consumer must reject.
func (c Candidate) validateZoneDerivation() error {
	if c.Structure != nil && c.Structure.Swing != nil {
		w := c.Structure.Swing
		if w.Class == "" || w.Strength == "" || !finite(w.AnchorPrice) || !finite(w.ProximalPrice) || !finite(w.DistalPrice) || !finite(w.ProminenceATR) || !finite(w.DepartureATR) || !finite(w.Efficiency) || w.BaseCandles < 1 {
			return fmt.Errorf("opportunity: zone swing needs a class, a strength, finite prices and measures and a base")
		}
		if w.SwingConfirmedAt <= 0 || w.BaseFormedAt <= 0 || w.DepartureConfirmedAt <= 0 {
			return fmt.Errorf("opportunity: zone swing needs the confirmation time of its swing, base and departure")
		}
		if w.ProximalPrice < c.Structure.Low-1e-9 || w.ProximalPrice > c.Structure.High+1e-9 || w.DistalPrice < c.Structure.Low-1e-9 || w.DistalPrice > c.Structure.High+1e-9 {
			return fmt.Errorf("opportunity: the proximal and distal prices of a zone are edges of its structure")
		}
	}
	if p := c.EntryPlan; p != nil {
		if p.Model == "" || p.Kind == "" || !finite(p.Price) || !finite(p.StopPips) || !finite(p.EffectiveRisk) || !finite(p.RoomR) || !finite(p.Target) || p.EffectiveRisk <= 0 {
			return fmt.Errorf("opportunity: entry plan needs a model, a kind and finite price, risk and room")
		}
		// The recommended price is the near edge of the published band: a BUY band's high, a SELL band's low (to the tick the band was rounded to).
		edge := c.Entry.Low
		if c.Direction == market.Buy {
			edge = c.Entry.High
		}
		if math.Abs(p.Price-edge) > 1e-6*math.Max(1, math.Abs(edge)) && !(p.Price >= c.Entry.Low-1e-9 && p.Price <= c.Entry.High+1e-9) {
			return fmt.Errorf("opportunity: the entry plan's price must lie in the published entry band")
		}
		for _, k := range p.Candidates {
			if k.Kind == "" || !finite(k.Price) || !finite(k.DepthFraction) {
				return fmt.Errorf("opportunity: entry plan candidates need a kind and finite price and depth")
			}
		}
	}
	return nil
}
