package strategyutil

import (
	"fmt"
	"math"
	"strings"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/reaction"
)

// TechniqueSpec is what one zone strategy contributes to a confirmed
// technique opportunity: its identity, evidence vocabulary and stop/target
// parameters. The decision itself (whether, which side, which band) is the
// frozen publisher's, never the spec's.
type TechniqueSpec struct {
	ID, Version string
	// Evidence is the strategy's reviewed evidence vocabulary: Zone is the
	// structure code, Confirmed the confirmed-reaction code.
	ZoneEvidence, ConfirmedEvidence string
	InvalidationLabel               string
	InvalidationBufferATR           float64
	MinimumTargetDistanceATR        float64
	ExpiryHours                     float64
	Fingerprint                     string
	// Target optionally names a structural target of the decision (CRT's
	// opposite H1 extreme). Without it the target is the nearest opposing
	// liquidity pool, or a fixed reward:risk beyond the entry when none is far
	// enough.
	Target func(*TechniqueDecision) (price float64, label string)
	// RequireStructuralTarget refuses a decision with no opposing liquidity far
	// enough away instead of inventing a fixed reward:risk target: a strategy
	// that sets it publishes only what has a real technical objective.
	RequireStructuralTarget bool
	Versions                opportunity.AnalysisProvenance
	// AnchorToReaction puts the invalidation beyond the extreme of the bars the confirmed reaction itself traded (ReactionAnchoredInvalidation).
	// The live legacy-family strategies set it; the replays that reproduce a retired or frozen publisher leave it off and keep the structural stop.
	AnchorToReaction bool
	// StopBudget is the instrument's stop envelope (see StopBudget): a structural stop wider than its cap is refused, never tightened; the zero value
	// leaves the candidate as it was.
	StopBudget StopBudget
	// DeepEntry gives the candidate's entry band the second chance every other zone strategy has (StopBudget.Fit, PR-E1): a band whose proximal edge is beyond the stop cap is
	// cut to the part from which the stop is within the cap, the invalidation never moving, instead of being refused. Off (the default) it is refused as before.
	DeepEntry bool
	// Barrier is the opposing-barrier policy the quality room is limited with (BarrierPolicy); the zero value is no barrier book.
	Barrier BarrierPolicy
	// PublishStructure puts the structure's own bounds on the candidate (Candidate.Structure) for display. The zone family sets it.
	PublishStructure bool
}

// structLowOrHigh is the structural invalidation: the far edge of the structure, one buffer beyond.
func structLowOrHigh(direction market.Direction, structLow, structHigh, buffer float64) float64 {
	if direction == market.Sell {
		return structHigh + buffer
	}
	return structLow - buffer
}

// techniqueFallbackTargetR is the nominal reward:risk of an opportunity with no
// opposing liquidity to aim at; the execution policy owns the real ladder.
const techniqueFallbackTargetR = 2.0

// TechniqueCandidate builds the confirmed opportunity for a frozen publisher
// decision: the published (proximal) entry band, the structural stop beyond the
// whole structure and beyond the reaction's own extreme, the nearest opposing liquidity as the nominal target, and the
// decision's own reaction and confluence as evidence.
func TechniqueCandidate(ctx *analysiscontext.MarketContext, dec *TechniqueDecision, spec TechniqueSpec) (opportunity.Candidate, bool) {
	if dec == nil {
		return opportunity.Candidate{}, false
	}
	d := dec.Detector
	atr := d.ATR
	low, high := dec.EntryLow(), dec.EntryHigh()
	structLow, structHigh := dec.Result.StructuralLow, dec.Result.StructuralHigh
	buffer := spec.InvalidationBufferATR * atr
	reference := high
	if dec.Direction == market.Sell {
		reference = low
	}
	if dec.ExecutionPrice != nil {
		reference = *dec.ExecutionPrice
	}
	// The invalidation lies beyond the structure and beyond the bars the reaction itself traded (ReactionAnchoredInvalidation); a decision with
	// no confirmation keeps the structural price.
	invalidation, anchored := structLowOrHigh(dec.Direction, structLow, structHigh, buffer), false
	if spec.AnchorToReaction {
		invalidation, anchored = ReactionAnchoredInvalidation(d.Frame.Bars, dec.Confirmation, dec.Direction, structLow, structHigh, buffer)
	}
	// The instrument stop budget refuses a stop wider than the cap and never moves the invalidation to make a setup fit. With DeepEntry the entry band may go deeper into the
	// structure to meet the cap (the same rule Demand, Supply, FVG, Order Block and Key Level apply); without it the entry is never moved either.
	var budgetCode string
	var publish bool
	if spec.DeepEntry && dec.ExecutionPrice == nil {
		var cutLow, cutHigh float64
		if cutLow, cutHigh, budgetCode, publish = spec.StopBudget.Fit(dec.Direction, low, high, invalidation); publish {
			low, high = cutLow, cutHigh
			reference = high
			if dec.Direction == market.Sell {
				reference = low
			}
		}
	} else {
		budgetCode, publish = spec.StopBudget.Apply(reference, invalidation)
	}
	if !publish {
		return opportunity.Candidate{}, false
	}
	var target float64
	var targetLabel string
	if spec.Target != nil {
		target, targetLabel = spec.Target(dec)
	} else {
		var ok bool
		if target, targetLabel, ok = nearestOpposingTarget(d, dec.Direction, reference, invalidation, spec.MinimumTargetDistanceATR*atr); !ok {
			return opportunity.Candidate{}, false
		}
		if spec.RequireStructuralTarget && targetLabel != "nearest_opposing_liquidity" {
			return opportunity.Candidate{}, false
		}
	}
	// A reaction-less decision (an accepted break with no touch and confirmation) is identified
	// and timed by the bar that produced it.
	conf := dec.Confirmation
	formedAt, confirmedAt := dec.FormedAt, dec.ConfirmedAt
	setupKey := fmt.Sprintf("zone:%s:break:%d", dec.ID, confirmedAt)
	if conf != nil {
		formedAt, confirmedAt = conf.TouchTime, conf.ConfirmationTime
		setupKey = fmt.Sprintf("zone:%s:rejection:%d:%d", dec.ID, conf.TouchTime, conf.ConfirmationTime)
	}
	evidence := techniqueEvidence(dec, spec)
	if anchored {
		evidence = append(evidence, ReactionExtremeEvidence)
	}
	if budgetCode != "" {
		evidence = append(evidence, budgetCode)
	}
	pip := d.Settings.PipSize
	geometry := QualityGeometry{
		Reference: reference, Invalidation: invalidation, Target: target, ATR: atr, PipSize: pip,
		Room: MeasureQualityRoom(ctx, dec.Direction == market.Buy, reference, invalidation, target, targetLabel != "fixed_reward_risk",
			spec.StopBudget, spec.Barrier.RoomParams(pip, ScalpRoomATR(ctx, atr)), 0),
	}
	var scored opportunity.StrategyQuality
	if dec.Score != nil {
		scored = dec.Score(dec, geometry)
	} else {
		scored = ZoneFamilyQuality(spec.ID, dec, geometry)
	}
	candidate, err := Candidate(CandidateSpec{
		ID: spec.ID, Version: spec.Version, SetupKey: setupKey, Symbol: ctx.Symbol, Direction: dec.Direction,
		EntryLow: low, EntryHigh: high, Invalidation: invalidation, InvalidationLabel: spec.InvalidationLabel,
		Target: target, TargetLabel: targetLabel, Evidence: evidence,
		Quality:  scored,
		FormedAt: formedAt, ConfirmedAt: confirmedAt, ExpiryHours: spec.ExpiryHours, Fingerprint: spec.Fingerprint,
	})
	if err != nil {
		return opportunity.Candidate{}, false
	}
	// The persistent identity of the thesis is the structure, not this
	// confirmation: a re-confirmation of the same structure is the same thesis.
	candidate.StructuralID = dec.ID
	if dec.Instance != nil && dec.Instance.Timeframe != "" {
		candidate.StructureTimeframe = market.Timeframe(dec.Instance.Timeframe)
	}
	if spec.PublishStructure && dec.Instance != nil {
		candidate.Structure = structureZone(dec, structLow, structHigh)
	}
	if conf != nil && conf.Type != "" {
		candidate.Reaction = &opportunity.ReactionConfirmation{
			ZoneID: dec.ID, TouchBarTime: conf.TouchTime, ConfirmationBarTime: conf.ConfirmationTime,
			ReactionType: "rejection", Pattern: conf.Type,
		}
	}
	candidate.DetectorConfluence = dec.Result.ConfluenceContext()
	candidate.Provenance = spec.Versions
	if candidate.Provenance.StructureVersion == "" {
		candidate.Provenance = opportunity.AnalysisProvenance{
			StructureVersion: "v2", LiquidityVersion: "v1", ZoneVersion: "v1", ConfigVersion: 3, ConfigFingerprint: spec.Fingerprint,
		}
	}
	return candidate, true
}

// structureZone is the structure the decision is anchored to, as drawn on its own timeframe: its whole bounds (not the clipped entry band), and the
// open time of the bar that completed it. The execution frame is M5.
func structureZone(dec *TechniqueDecision, low, high float64) *opportunity.StructureZone {
	timeframe := market.M5
	if dec.Instance.Timeframe != "" {
		timeframe = market.Timeframe(dec.Instance.Timeframe)
	}
	formedAt := dec.Instance.OriginTime
	if bars := dec.Detector.Frame.Bars; formedAt == 0 && dec.Instance.OriginIndex >= 0 && dec.Instance.OriginIndex < len(bars) {
		formedAt = bars[dec.Instance.OriginIndex].Time
	}
	return &opportunity.StructureZone{Timeframe: timeframe, Low: low, High: high, FormedAt: formedAt}
}

// nearestOpposingTarget is the nearest unswept opposing liquidity at least the
// minimum distance from the entry; without one, a fixed reward:risk beyond it.
// Whether the room is enough is the execution policy's decision, not a filter.
func nearestOpposingTarget(d *LegacyDetector, direction market.Direction, reference, invalidation, minimum float64) (float64, string, bool) {
	want := "buy"
	if direction == market.Sell {
		want = "sell"
	}
	best, bestDistance := 0.0, math.Inf(1)
	for _, pool := range d.Frame.Pools {
		if pool.Side != want {
			continue
		}
		distance := pool.Level - reference
		if direction == market.Sell {
			distance = reference - pool.Level
		}
		if distance >= minimum && distance < bestDistance {
			best, bestDistance = pool.Level, distance
		}
	}
	if !math.IsInf(bestDistance, 1) {
		return best, "nearest_opposing_liquidity", true
	}
	risk := math.Abs(reference - invalidation)
	if risk <= 0 {
		return 0, "", false
	}
	if direction == market.Sell {
		return reference - techniqueFallbackTargetR*risk, "fixed_reward_risk", true
	}
	return reference + techniqueFallbackTargetR*risk, "fixed_reward_risk", true
}

// techniqueEvidence is the zone and confirmation evidence, plus the higher
// timeframe the zone was built on when it is not the execution frame's.
func techniqueEvidence(dec *TechniqueDecision, spec TechniqueSpec) []string {
	evidence := []string{spec.ZoneEvidence}
	// The confirmation evidence is published only when a confirming candle showed it: with analysis.require_candle_confirmation false a decision can stand on
	// the structure and the touch alone, and then says so with CandleConfirmationOptionalEvidence instead.
	if dec.Confirmation == nil || dec.Confirmation.Type != "" {
		evidence = append(evidence, spec.ConfirmedEvidence)
	} else {
		evidence = append(evidence, CandleConfirmationOptionalEvidence)
	}
	if dec.Instance != nil && dec.Instance.Timeframe != "" {
		evidence = append(evidence, "htf_zone_"+strings.ToLower(dec.Instance.Timeframe))
	}
	return evidence
}

// ReactionFactors mirrors _reaction_factors: the evidence a confirmation
// actually showed, mapped onto the common confluence rubric. sessionSweep is the
// measured session context (LegacyDetector.SessionSweepContext): the frozen scanner
// set it on every decision.
func ReactionFactors(confirmationType string, htfAligned bool, touches int, sessionSweep bool) confluence.Factors {
	return confluence.Factors{
		HTFAligned:          htfAligned,
		Touches:             touches,
		WickRejection:       confirmationType == reaction.TypeWickRejection,
		DisplacementGrade:   confirmationType == reaction.TypeEngulfing,
		StructuralAgreement: confirmationType == reaction.TypeSweepReclaim || confirmationType == reaction.TypeStrongReclaim,
		SessionContext:      sessionSweep,
	}
}
