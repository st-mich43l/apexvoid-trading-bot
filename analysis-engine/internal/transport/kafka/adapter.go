package kafka

import (
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/candle"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

// OpportunityPayloadFromCandidate is the single producer-side adapter from
// the transport-independent strategy domain into the neutral Kafka event.
func OpportunityPayloadFromCandidate(c opportunity.Candidate, algo AlgorithmVersion) OpportunityPayload {
	return opportunityPayloadFromCandidate(c, algo, 0)
}

// OpportunityPayloadFromRecoveredCandidate is the explicit post-bootstrap
// lifecycle-recovery form. It never changes the candidate's technical
// CreatedAt; RecoveredAt is a separate transport fact consumed only by the
// recovery-safe Algo Bot path.
func OpportunityPayloadFromRecoveredCandidate(c opportunity.Candidate, algo AlgorithmVersion, recoveredAt int64) OpportunityPayload {
	return opportunityPayloadFromCandidate(c, algo, recoveredAt)
}

func opportunityPayloadFromCandidate(c opportunity.Candidate, algo AlgorithmVersion, recoveredAt int64) OpportunityPayload {
	targets := make([]TargetPayload, len(c.Targets))
	for i, t := range c.Targets {
		targets[i] = TargetPayload{Price: PriceLevelPayload{Price: float64(t.Price.Price), Label: t.Price.Label}}
	}
	evidence := make([]EvidencePayload, len(c.Evidence))
	for i, e := range c.Evidence {
		evidence[i] = EvidencePayload{Code: e.Code}
	}
	var technical *TechnicalContextPayload
	if c.Technical != nil {
		technical = &TechnicalContextPayload{
			ATR: c.Technical.ATR, ReferencePrice: c.Technical.ReferencePrice, ReferenceTime: c.Technical.ReferenceTime,
		}
		if c.Technical.BiasDirection.IsValid() {
			technical.Bias = &BiasPayload{Direction: string(c.Technical.BiasDirection), Layer: c.Technical.BiasLayer}
		}
		if c.Technical.Confirmation != nil {
			r := c.Technical.Confirmation
			technical.Confirmation = &ReactionConfirmationPayload{
				ZoneID: r.ZoneID, TouchBarTime: r.TouchBarTime, ConfirmationBarTime: r.ConfirmationBarTime, ReactionType: r.ReactionType, Pattern: r.Pattern,
			}
		}
		technical.CandleEvidence = candleEvidencePayload(c.Technical.CandleEvidence)
		technical.MAD = madContextPayload(c.Technical.MAD)
		technical.Confluence = confluenceContextPayload(c.Technical.Confluence)
		for _, higher := range c.Technical.HigherTimeframes {
			technical.HigherTimeframes = append(technical.HigherTimeframes, HigherTimeframeBiasPayload{
				Timeframe: string(higher.Timeframe), Direction: string(higher.Direction), Layer: higher.Layer, ReferenceTime: higher.ReferenceTime,
			})
		}
	}
	if technical != nil && c.Swing != nil {
		technical.Swing = c.Swing.Clone()
	}
	var stopEnvelope *StopEnvelopePayload
	if c.StopEnvelope != nil {
		stopEnvelope = &StopEnvelopePayload{
			FloorPips: c.StopEnvelope.FloorPips, CapPips: c.StopEnvelope.CapPips,
			DesiredMinimumPips: c.StopEnvelope.DesiredMinimumPips, Source: c.StopEnvelope.Source,
		}
	}
	var structurePayload *StructurePayload
	if c.Structure != nil {
		structurePayload = &StructurePayload{Timeframe: string(c.Structure.Timeframe), Low: c.Structure.Low, High: c.Structure.High, FormedAt: c.Structure.FormedAt}
		if w := c.Structure.Swing; w != nil {
			structurePayload.Swing = &ZoneSwingPayload{
				ZoneID: w.ZoneID, Class: w.Class, Strength: w.Strength, AnchorPrice: w.AnchorPrice, ProximalPrice: w.ProximalPrice, DistalPrice: w.DistalPrice,
				SwingConfirmedAt: w.SwingConfirmedAt, BaseFormedAt: w.BaseFormedAt, DepartureConfirmedAt: w.DepartureConfirmedAt, BaseCandles: w.BaseCandles,
				ProminenceATR: w.ProminenceATR, DepartureATR: w.DepartureATR, Efficiency: w.Efficiency, External: w.External, Shift: w.Shift,
			}
		}
	}
	var execution *ExecutionPayload
	if x := c.Execution; x != nil {
		execution = &ExecutionPayload{
			Model: string(opportunity.ExecutionSinglePrice), Price: x.Price, Timeframe: string(x.Timeframe),
			ProjectedAt: x.ProjectedAt, ValidUntil: x.ValidUntil, Proximity: x.Proximity, SlopePerBar: x.SlopePerBar,
		}
	}
	return OpportunityPayload{
		Execution: execution, EntryPlan: entryPlanPayload(c.EntryPlan), TechnicalContext: technical, StopEnvelope: stopEnvelope, Structure: structurePayload,
		ID: c.ID, Strategy: string(c.Strategy), Symbol: string(c.Symbol), Timeframe: string(c.ObservedTimeframe), StructureTimeframe: string(c.StructureTimeframe), Direction: string(c.Direction),
		Entry:        EntryZonePayload{Low: c.Entry.Low, High: c.Entry.High},
		Invalidation: PriceLevelPayload{Price: float64(c.Invalidation.Price), Label: c.Invalidation.Label},
		Targets:      targets, Evidence: evidence,
		Quality:          QualityPayload{Overall: c.Quality.Overall, Components: c.Quality.Components},
		AlgorithmVersion: AlgorithmVersionPayload{Structure: algo.Structure, Liquidity: algo.Liquidity},
		FormedAt:         c.FormedAt, CreatedAt: c.CreatedAt, ExpiresAt: c.ExpiresAt, RecoveredAt: recoveredAt,
	}
}

func confluenceContextPayload(c *opportunity.ConfluenceContext) *ConfluenceContextPayload {
	if c == nil {
		return nil
	}
	payload := &ConfluenceContextPayload{
		Version: c.Version, SelectedStars: c.SelectedStars, V1Stars: c.V1Stars,
		V2Stars: c.V2Stars, V2Raw: c.V2Raw, RawFactorScore: c.RawFactorScore,
		ZoneQualityScore: c.ZoneQualityScore, MADBonus: c.MADBonus,
		Factors: ConfluenceFactorsPayload{
			HTFAligned: c.Factors.HTFAligned, Touches: c.Factors.Touches,
			WickRejection: c.Factors.WickRejection, DisplacementGrade: c.Factors.DisplacementGrade,
			SessionContext: c.Factors.SessionContext, StructuralAgreement: c.Factors.StructuralAgreement,
			FibTouch: c.Factors.FibTouch, CHoCH: c.Factors.CHoCH,
		},
	}
	if c.FibLevel != nil {
		payload.FibLevel = &FibonacciLevelPayload{
			Ratio: c.FibLevel.Ratio, Price: c.FibLevel.Price,
			Kind: c.FibLevel.Kind, DistanceATR: c.FibLevel.DistanceATR,
		}
	}
	if c.GradeAGrab != nil {
		payload.GradeAGrab = &LiquidityGrabPayload{
			PoolID: c.GradeAGrab.PoolID, SweptAt: c.GradeAGrab.SweptAt,
			ReclaimedAt: c.GradeAGrab.ReclaimedAt,
		}
	}
	return payload
}

func madContextPayload(m *opportunity.MADContext) *MADContextPayload {
	if m == nil {
		return nil
	}
	active := m.Active
	payload := &MADContextPayload{
		Version: m.Version, Phase: m.Phase, Confidence: m.Confidence, Affinity: m.Affinity,
		Direction: m.Direction, SweepSide: m.SweepSide, Reclaim: m.Reclaim,
		RangeQualityATR: m.RangeQualityATR, BreakDistanceATR: m.BreakDistanceATR,
		DisplacementATR: m.DisplacementATR, AcceptanceCloses: m.AcceptanceCloses,
		SweepPenetrationATR: m.SweepPenetrationATR, ReclaimDepthATR: m.ReclaimDepthATR,
		ReasonCode: m.ReasonCode,
		Timeframe:  m.Timeframe, ObservedAt: m.ObservedAt, Relation: m.Relation,
		RelationReasons: append([]string(nil), m.RelationReasons...), EvidenceIDs: append([]string(nil), m.EvidenceIDs...),
	}
	if m.Timeframe != "" {
		payload.Active = &active
	}
	if r := m.Range; r != nil {
		payload.Range = &MADRangePayload{
			ID: r.ID, Kind: r.Kind, Timeframe: r.Timeframe, High: r.High, Low: r.Low, FormedFrom: r.FormedFrom,
			SealedAt: r.SealedAt, BarCount: r.BarCount, ExpectedBars: r.ExpectedBars,
		}
	}
	if q := m.Sequence; q != nil {
		payload.Sequence = &MADSequencePayload{
			ID: q.ID, Status: q.Status, Stages: append([]string(nil), q.Stages...), Direction: q.Direction,
			SweepSide: q.SweepSide, SweptLevel: q.SweptLevel, SweepAt: q.SweepAt, ReclaimAt: q.ReclaimAt,
			SweepPenetrationATR: q.SweepPenetrationATR, ReclaimDepthATR: q.ReclaimDepthATR,
			ExpansionDirection: q.ExpansionDirection, ExpansionBasis: q.ExpansionBasis,
			ExpansionStartedAt: q.ExpansionStartedAt, ExpansionConfirmedAt: q.ExpansionConfirmedAt,
			ExpansionStrength: q.ExpansionStrength, InvalidationReason: q.InvalidationReason, Note: q.Note,
		}
	}
	return payload
}

func candleEvidencePayload(e *candle.Evidence) *CandleEvidencePayload {
	if e == nil {
		return nil
	}
	p := &CandleEvidencePayload{Version: e.Version, Direction: e.Direction, BaseScore: e.BaseScore, SynergyBonus: e.SynergyBonus, FinalScore: e.FinalScore, PrimaryPattern: e.PrimaryPattern, AllPatterns: append([]string(nil), e.AllPatterns...)}
	if r := e.Rejection; r != nil {
		p.Rejection = &CandleRejectionPayload{Score: r.Score, Patterns: append([]string(nil), r.Patterns...), WickFraction: r.WickFraction, BodyFraction: r.BodyFraction, CloseLocation: r.CloseLocation, Sweep: r.Sweep, SweepPenetrationATR: r.SweepPenetrationATR, Reclaim: r.Reclaim, ReclaimDepthATR: r.ReclaimDepthATR}
	}
	if d := e.Displacement; d != nil {
		p.Displacement = &CandleDisplacementPayload{Score: d.Score, Patterns: append([]string(nil), d.Patterns...), BodyATR: d.BodyATR, RangeATR: d.RangeATR, BodyDominance: d.BodyDominance, CloseLocation: d.CloseLocation, Reclaim: d.Reclaim, ReclaimDepthATR: d.ReclaimDepthATR, Engulfing: d.Engulfing, EngulfingQuality: d.EngulfingQuality}
	}
	if s := e.Sequence; s != nil {
		p.Sequence = &CandleSequencePayload{Score: s.Score, Patterns: append([]string(nil), s.Patterns...), Bars: s.Bars}
	}
	if i := e.Indecision; i != nil {
		p.Indecision = &CandleIndecisionPayload{Doji: i.Doji, SpinningTop: i.SpinningTop, InsideBar: i.InsideBar, BodyFraction: i.BodyFraction, CompressionScore: i.CompressionScore}
	}
	return p
}

func entryPlanPayload(p *opportunity.EntryPlan) *EntryPlanPayload {
	if p == nil {
		return nil
	}
	out := &EntryPlanPayload{
		Model: p.Model, Kind: p.Kind, Price: p.Price, DepthFraction: p.DepthFraction, StopPips: p.StopPips, EffectiveRisk: p.EffectiveRisk,
		RoomR: p.RoomR, Target: p.Target, TargetLabel: p.TargetLabel, Candidates: make([]EntryPlanCandidatePayload, 0, len(p.Candidates)),
	}
	for _, k := range p.Candidates {
		out.Candidates = append(out.Candidates, EntryPlanCandidatePayload{Kind: k.Kind, Price: k.Price, DepthFraction: k.DepthFraction, Feasible: k.Feasible, Rejected: k.Rejected})
	}
	return out
}
