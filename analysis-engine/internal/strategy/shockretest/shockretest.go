// Package shockretest implements Shock Retest as an independent Go strategy: gold keeps adjusting for longer than five minutes after a volatility
// shock (Awartani, Hussain and Virk 2024; Cai, Cheung and Wong 2001), so the first pullback into the 50 to 61.8 percent retracement of the shock
// leg, rejected in the shock direction, continues toward the shock extreme. The shock is price-defined: the engine has no economic calendar, and
// the strategy behaves identically live and in replay.
//
// Every fact is read from closed M5 candles only. See docs/strategies/shock_retest.md.
package shockretest

import (
	"fmt"
	"math"
	"strings"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/quality"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

const ID strategy.StrategyID = "shock_retest"

// Version is the Shock Retest technical contract version.
const Version = "v4"

type Strategy struct {
	strategyutil.RefusalCounter
	cfg         Config
	detector    strategyutil.LegacyDetectorSettings
	budget      strategyutil.StopBudget
	barrier     strategyutil.BarrierPolicy
	fingerprint string

	mu       sync.Mutex
	refusals map[strategy.Refusal]int64
	counted  map[string]struct{}
}

// maxCountedRefusals bounds the dedupe memory: a refusal is only re-read for a few hours, so older identities are never seen again.
const maxCountedRefusals = 4096

func New(c strategy.Config) (strategy.Strategy, error) {
	if c.ID != ID {
		return nil, fmt.Errorf("shock_retest: wrong ID")
	}
	cfg, err := parseConfig(c.Parameters)
	if err != nil {
		return nil, err
	}
	detector, err := strategyutil.ParseLegacyDetectorSettings(c.Parameters)
	if err != nil {
		return nil, err
	}
	budget, err := strategyutil.ParseStopBudget(c.Parameters)
	if err != nil {
		return nil, fmt.Errorf("shock_retest: %w", err)
	}
	barrier, err := strategyutil.ParseBarrierPolicy(c.Parameters)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", "shock_retest", err)
	}
	s := &Strategy{cfg: cfg, detector: detector, budget: budget, barrier: barrier, fingerprint: strategyutil.Fingerprint(string(c.ID), c.Version, c.Parameters)}
	s.budget.Refusals = &s.RefusalCounter
	s.cfg.StopBudget.Refusals = &s.RefusalCounter
	return s, nil
}

func (s *Strategy) ID() strategy.StrategyID { return ID }

// RequiredTimeframes is M5: Shock Retest evaluates once per closed M5 candle.
func (s *Strategy) RequiredTimeframes() []market.Timeframe { return []market.Timeframe{market.M5} }

func (s *Strategy) Evaluate(ctx *analysiscontext.MarketContext) []opportunity.Candidate {
	analysis, candidates := s.Analyze(ctx)
	s.countRefusals(analysis.Rejections)
	return candidates
}

// countRefusals records each distinct refused episode once under its reason and the frame it was read on, so strategy_refused{strategy="shock_retest",
// structure_timeframe, reason} says why a real shock did not become an opportunity (no retest, retest too deep or not rejected, stop over the cap, no target room,
// duplicate thesis, ...).
func (s *Strategy) countRefusals(rejections []Rejection) {
	if len(rejections) == 0 {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.refusals == nil {
		s.refusals = map[strategy.Refusal]int64{}
	}
	if s.counted == nil || len(s.counted) > maxCountedRefusals {
		s.counted = map[string]struct{}{}
	}
	for _, r := range rejections {
		frame := r.Frame
		if frame == "" {
			frame = market.M5
		}
		id := fmt.Sprintf("%s|%s|%s|%d", r.Reason, frame, r.Direction, r.At)
		if _, seen := s.counted[id]; seen {
			continue
		}
		s.counted[id] = struct{}{}
		s.refusals[strategy.Refusal{Reason: r.Reason, Timeframe: frame}]++
	}
}

// TakeRefusals returns the refusals counted since the last call and resets them (strategy.RefusalReporter).
func (s *Strategy) TakeRefusals() map[strategy.Refusal]int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := s.refusals
	s.refusals = nil
	return out
}

// Analyze is Evaluate plus the full technical account: every setup, and every real episode that a rule refused, with its exact reason.
func (s *Strategy) Analyze(ctx *analysiscontext.MarketContext) (Analysis, []opportunity.Candidate) {
	if ctx == nil || !strategyutil.SymbolAllowed(s.cfg.Symbols, ctx.Symbol) {
		return Analysis{}, nil
	}
	m5 := ctx.Timeframes[market.M5]
	if m5 == nil || len(m5.Candles) == 0 {
		return Analysis{}, nil
	}
	in := Input{M5: m5.Candles, Frames: map[market.Timeframe][]market.Candle{}}
	for _, tf := range s.cfg.StructureTimeframes {
		if tf == market.M5 {
			continue
		}
		if frame := ctx.Timeframes[tf]; frame != nil {
			in.Frames[tf] = frame.Candles
		}
	}
	analysis := Detect(s.cfg, in)
	var candidates []opportunity.Candidate
	kept := analysis.Setups[:0:0]
	built := make([]opportunity.Candidate, 0, len(analysis.Setups))
	for _, setup := range analysis.Setups {
		candidate, reason := s.candidate(ctx, setup)
		if reason != "" {
			analysis.Rejections = append(analysis.Rejections, Rejection{Reason: reason, Direction: setup.Direction, At: setup.ConfirmedAt, Frame: setup.Frame})
			continue
		}
		kept = append(kept, setup)
		built = append(built, candidate)
	}
	// One candidate per thesis: the same shock retest found on more than one frame (the same direction, overlapping retracement bands, confirmed within three M5 bars)
	// is one thesis and the higher frame publishes; the others are counted duplicate_thesis on their own frames.
	dropped := make([]bool, len(kept))
	for i := range kept {
		for j := range kept {
			if i == j || dropped[j] || !sameThesis(kept[i], kept[j]) {
				continue
			}
			if mi, _ := kept[i].Frame.Minutes(); mi < minutesOf(kept[j].Frame) {
				dropped[i] = true
				analysis.Rejections = append(analysis.Rejections, Rejection{Reason: ReasonDuplicateThesis, Direction: kept[i].Direction, At: kept[i].ConfirmedAt, Frame: kept[i].Frame})
				break
			}
		}
	}
	final := kept[:0:0]
	for i, setup := range kept {
		if dropped[i] {
			continue
		}
		final = append(final, setup)
		candidates = append(candidates, built[i])
	}
	analysis.Setups = final
	return analysis, candidates
}

func minutesOf(tf market.Timeframe) int {
	m, _ := tf.Minutes()
	return m
}

// sameThesis: a different frame, the same direction, retracement bands that overlap and confirmations at most three M5 bars apart.
func sameThesis(a, b Setup) bool {
	if a.Frame == b.Frame || a.Direction != b.Direction {
		return false
	}
	if math.Abs(float64(a.ConfirmedAt-b.ConfirmedAt)) > 3*float64(m5Seconds) {
		return false
	}
	return a.RetracementLow <= b.RetracementHigh && b.RetracementLow <= a.RetracementHigh
}

// factors scores the shared confluence rubric from MEASURED facts only: the shock leg's displacement, the rejection wick actually observed and the
// higher-timeframe alignment the engine read.
func (s *Strategy) factors(ctx *analysiscontext.MarketContext, setup Setup) confluence.Factors {
	return confluence.Factors{
		HTFAligned:        ctx.Legacy != nil && ctx.Legacy.AlignedWithHTF(setup.Direction),
		WickRejection:     setup.WickRejection,
		DisplacementGrade: setup.LegATR >= s.cfg.DisplacementGradeATR,
	}
}

func (s *Strategy) candidate(ctx *analysiscontext.MarketContext, setup Setup) (opportunity.Candidate, string) {
	factors := s.factors(ctx, setup)
	score := confluence.Evaluate(confluence.ZoneQuality{}, factors, s.detector.Confluence, 0)
	if score.SelectedStars < s.detector.ConfluenceFloor {
		return opportunity.Candidate{}, ReasonConfluenceBelowFloor
	}
	reference := setup.EntryHigh
	if setup.Direction == market.Sell {
		reference = setup.EntryLow
	}
	budgetCode, publish := s.budget.Apply(reference, setup.Stop)
	if !publish {
		return opportunity.Candidate{}, ReasonRiskExceedsEnvelope
	}
	side := strings.ToLower(string(setup.Direction))
	structuralID := fmt.Sprintf("technique:shock_retest:%s:%d", side, setup.OriginTime)
	evidence := []string{"m5_volatility_shock", "m5_shock_first_retest"}
	// With optional candle confirmation the retest candle may not be a rejection;
	// the evidence code and the Reaction are published only for a real one.
	rejected := setup.WickRejection || setup.Engulfing
	if rejected {
		evidence = append(evidence, "m5_shock_retest_rejection")
	} else {
		evidence = append(evidence, strategyutil.CandleConfirmationOptionalEvidence)
	}
	pattern := "wick_rejection"
	if setup.Engulfing {
		pattern = "engulfing"
	}
	if budgetCode != "" {
		evidence = append(evidence, budgetCode)
	}
	if setup.WidenedToMinimum {
		evidence = append(evidence, strategyutil.EntryBandWidenedEvidence)
	}
	if setup.BudgetCode != "" {
		evidence = append(evidence, setup.BudgetCode)
	}
	if setup.Frame != "" && setup.Frame != market.M5 {
		evidence = append(evidence, "structure_tf_"+strings.ToLower(string(setup.Frame)))
	}
	model := quality.New(QualityModel)
	model.Measure("technical_rr", setup.TechnicalRR)
	model.Measure("technical_risk_pips", setup.RiskPips)
	model.Measure("shock_leg_atr", setup.LegATR)
	model.Measure("threshold_stop_buffer_pips", setup.StopBufferPips)
	model.Measure("threshold_stop_buffer_atr", setup.StopBufferATR)
	code, momentum, has := strategyutil.SessionMomentumEvidence(ctx, setup.ConfirmedAt, setup.Direction, s.cfg.SessionMomentumMinATR)
	if has {
		model.Measure("session_momentum_atr", momentum)
	}
	if code != "" {
		evidence = append(evidence, code)
	}
	qc := qualityContext{htfAligned: factors.HTFAligned}
	if m5 := ctx.Timeframes[market.M5]; m5 != nil {
		if m5.Legacy != nil {
			qc.localTrend = m5.Legacy.Structure
		}
		if n := len(m5.Candles); n > 0 {
			qc.price = m5.Candles[n-1].Close
		}
	}
	if d, ok := strategyutil.NewLegacyDetector(ctx, market.M5, setup.Direction, s.detector); ok {
		qc.choch = d.RecentCHoCH(maxInt(1, s.detector.ReactionLookbackBars))
	}
	qc.pipSize = s.cfg.PipSize
	qc.room = s.qualityRoom(ctx, setup, reference)
	s.score(model, setup, qc)
	candidate, err := strategyutil.Candidate(strategyutil.CandidateSpec{
		ID: string(ID), Version: Version,
		SetupKey: fmt.Sprintf("shock_retest:%s:%d:%d:%d", side, setup.OriginTime, setup.ShockTime, setup.ConfirmedAt),
		Symbol:   ctx.Symbol, Direction: setup.Direction,
		EntryLow: setup.EntryLow, EntryHigh: setup.EntryHigh,
		Invalidation: setup.Stop, InvalidationLabel: "retest_extreme_lost",
		Target: setup.Target, TargetLabel: setup.TargetKind,
		Evidence: evidence,
		Quality:  opportunity.StrategyQuality{Overall: model.Overall(), Components: model.Components()},
		FormedAt: setup.ShockTime, ConfirmedAt: setup.ConfirmedAt,
		ExpiryHours: s.cfg.ExpiryHours, Fingerprint: s.fingerprint,
	})
	if err != nil {
		return opportunity.Candidate{}, ReasonInvalidStopGeometry
	}
	// The persistent identity of the thesis is the shock: its first candle and side. A later confirmation of the same shock is the same thesis.
	candidate.StructuralID = structuralID
	// A setup found on M15 or H1 stands on that frame's retracement band: a close of THAT frame beyond its far edge withdraws it (the engine's structure-close rule,
	// structure_close_buffer_atr). An M5 setup keeps v2's lifetime (expiry only), so the rollback is exact.
	if setup.Frame != "" && setup.Frame != market.M5 {
		candidate.StructureTimeframe = setup.Frame
		candidate.Structure = &opportunity.StructureZone{Timeframe: setup.Frame, Low: setup.RetracementLow, High: setup.RetracementHigh, FormedAt: setup.ShockTime}
	}
	if rejected {
		candidate.Reaction = &opportunity.ReactionConfirmation{
			ZoneID: structuralID, TouchBarTime: setup.RetestTime, ConfirmationBarTime: setup.ConfirmedAt,
			ReactionType: "rejection", Pattern: pattern,
		}
	}
	candidate.DetectorConfluence = confluenceContext(score)
	return candidate, ""
}

func confluenceContext(score confluence.Score) *opportunity.ConfluenceContext {
	return &opportunity.ConfluenceContext{
		Version: score.Version, SelectedStars: score.SelectedStars, V1Stars: score.V1Stars, V2Stars: score.V2Stars,
		V2Raw: score.V2Raw, RawFactorScore: score.RawFactorScore, ZoneQualityScore: score.ZoneQualityScore, MADBonus: score.MADBonus,
		Factors: opportunity.ConfluenceFactors{
			HTFAligned: score.Factors.HTFAligned, Touches: score.Factors.Touches, WickRejection: score.Factors.WickRejection,
			DisplacementGrade: score.Factors.DisplacementGrade, SessionContext: score.Factors.SessionContext,
			StructuralAgreement: score.Factors.StructuralAgreement, FibTouch: score.Factors.FibTouch, CHoCH: score.Factors.CHoCH,
		},
	}
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}
