// Package ifvg implements the Inversion Fair Value Gap as an independent Go
// strategy. It owns its own gap: three consecutive closed M5 candles whose outer
// wicks leave a gap wide enough in ATR, made by a real displacement candle. The
// gap is inverted only by a candle that CLOSES through its far bound by a buffer
// with measured body, close location and displacement; a wick through it is not
// an inversion. The inverted gap then needs a fresh retest strictly after the
// inversion and a directional rejection candle that closes back on the new side.
// The stop sits beyond the gap and the retest's own extreme, and the target is the
// nearest credible opposing swing with room.
//
// See docs/strategies/ifvg.md for the specification, the mathematics and the
// intentional differences from the frozen Python publisher this replaced.
package ifvg

import (
	"fmt"
	"math"
	"sort"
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

const ID strategy.StrategyID = "ifvg"

// Version is the technical contract version. v3 replaces the Python-parity v2 (a
// first close through the gap by any amount, any reaction, a fabricated strength).
// v4 (S3, owner rules 23 Nov and 2 Dec 2026) adds structure frames M5/M15/H1, an own require_confirmation switch and the entry band widened to the minimum entry zone.
const Version = "v5"

type Strategy struct {
	cfg         Config
	detector    strategyutil.LegacyDetectorSettings
	budget      strategyutil.StopBudget // the instrument stop envelope the engine injects; read only to score room against the risk execution takes
	fingerprint string

	mu       sync.Mutex
	refusals map[strategy.Refusal]int64
	counted  map[string]struct{}
}

// maxCountedRefusals bounds the dedupe memory: a refusal is only re-read for a few hours, so older identities are never seen again.
const maxCountedRefusals = 4096

// ParseConfig reads the iFVG parameters; exported so replay and certification
// tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func New(c strategy.Config) (strategy.Strategy, error) {
	if c.ID != ID {
		return nil, fmt.Errorf("ifvg: wrong strategy ID %q", c.ID)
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
		return nil, fmt.Errorf("ifvg: %w", err)
	}
	return &Strategy{cfg: cfg, detector: detector, budget: budget, fingerprint: strategyutil.Fingerprint(string(c.ID), c.Version, c.Parameters)}, nil
}

func (s *Strategy) ID() strategy.StrategyID                { return ID }
func (s *Strategy) RequiredTimeframes() []market.Timeframe { return []market.Timeframe{market.M5} }

func (s *Strategy) Evaluate(ctx *analysiscontext.MarketContext) []opportunity.Candidate {
	_, candidates := s.Analyze(ctx)
	return candidates
}

// refuse counts one refused episode under its reason and the frame it was read on (strategy_refused{strategy="ifvg", reason, timeframe}), once per identity.
func (s *Strategy) refuse(id string, frame market.Timeframe, reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.counted == nil || len(s.counted) > maxCountedRefusals {
		s.counted = map[string]struct{}{}
	}
	key := id + "|" + reason
	if _, seen := s.counted[key]; seen {
		return
	}
	s.counted[key] = struct{}{}
	if s.refusals == nil {
		s.refusals = map[strategy.Refusal]int64{}
	}
	s.refusals[strategy.Refusal{Reason: reason, Timeframe: frame}]++
}

// TakeRefusals returns the refusals counted since the last call and resets them (strategy.RefusalReporter).
func (s *Strategy) TakeRefusals() map[strategy.Refusal]int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := s.refusals
	s.refusals = nil
	return out
}

// countRefusals records every inverted gap that was really retested (touched, or whose rejection was confirmed) and did not become an opportunity, by the reason.
func (s *Strategy) countRefusals(episodes []Episode, frame market.Timeframe) {
	for _, ep := range episodes {
		if ep.Setup != nil || ep.Reason == "" || ep.TouchTime == 0 && ep.State != StateRejectionConfirmed {
			continue
		}
		s.refuse(fmt.Sprintf("%s|%s", frame, ep.Key()), frame, ep.Reason)
	}
}

func periodSeconds(frame market.Timeframe) int64 {
	if minutes, ok := frame.Minutes(); ok && frame != "" {
		return int64(minutes) * 60
	}
	return m5Seconds
}

// published is one candidate a frame produced, with what the thesis order needs.
type published struct {
	frame     market.Timeframe
	setup     Setup
	candidate opportunity.Candidate
}

// Analyze is Evaluate plus the full technical account: every inversion episode of every listed frame, its lifecycle state and the exact reason a confirmed rejection
// was not published. For each listed frame the gap and its inversion are read on that frame's closed bars and ATR, and the retest, its rejection, the stop and the
// entry on M5; one candidate per thesis is published (the same inverted gap found on several frames is one thesis: the higher frame, then more stars, then the nearer
// entry).
func (s *Strategy) Analyze(ctx *analysiscontext.MarketContext) (Analysis, []opportunity.Candidate) {
	if ctx == nil {
		return Analysis{}, nil
	}
	m5 := ctx.Timeframes[market.M5]
	if m5 == nil || len(m5.Candles) == 0 {
		return Analysis{}, nil
	}
	latest := m5.Candles[len(m5.Candles)-1]
	var total Analysis
	var found []published
	for _, tf := range s.cfg.StructureTimeframes {
		structure := m5.Candles
		period := m5Seconds
		if tf != market.M5 {
			frame := ctx.Timeframes[tf]
			if frame == nil || len(frame.Candles) == 0 {
				continue
			}
			period = periodSeconds(tf)
			// A frame's bars are known only once they have closed: never a bar still forming when the last M5 bar closed.
			structure = frame.Candles
			for len(structure) > 0 && structure[len(structure)-1].Time+period > latest.Time+m5Seconds {
				structure = structure[:len(structure)-1]
			}
			if len(structure) == 0 {
				continue
			}
		}
		window := structure
		if need := s.cfg.requiredHistory(); len(window) > need {
			window = window[len(window)-need:]
		}
		fine := window
		if tf != market.M5 {
			// The M5 bars from the start of the structure window: the retest of any episode of the window lies in them.
			first := sort.Search(len(m5.Candles), func(i int) bool { return m5.Candles[i].Time >= window[0].Time })
			fine = m5.Candles[first:]
			if need := s.cfg.requiredHistory(); len(fine) > need {
				fine = fine[len(fine)-need:]
			}
		}
		if len(fine) == 0 {
			continue
		}
		raw := detectRaw(s.cfg, window, period, fine)
		for i := range raw {
			raw[i].Frame = tf
			if tf != market.M5 {
				raw[i].Gap.Frame = tf
				raw[i].Gap.ID = fmt.Sprintf("fvg:%s:%s:%d", strings.ToLower(string(tf)), raw[i].Gap.Role, raw[i].Gap.FormedAt)
			}
			if raw[i].Setup != nil {
				raw[i].Setup.Frame, raw[i].Setup.Gap = tf, raw[i].Gap
			}
		}
		built := map[string]opportunity.Candidate{}
		key := func(setup Setup) string {
			return fmt.Sprintf("%s/%s/%d/%d", setup.Direction, setup.Gap.ID, setup.Inversion.Time, setup.ConfirmedAt)
		}
		// The confluence floor is applied while choosing among inversions made in the same move on this frame, so a stronger sibling that fails it never hides a
		// weaker one that passes.
		analysis := resolve(raw, func(setup Setup) bool {
			candidate, ok := s.candidate(ctx, m5, setup)
			if ok {
				built[key(setup)] = candidate
			}
			return ok
		})
		s.countRefusals(analysis.Episodes, tf)
		for _, setup := range analysis.Setups {
			found = append(found, published{frame: tf, setup: setup, candidate: built[key(setup)]})
		}
		total.Setups = append(total.Setups, analysis.Setups...)
		total.Episodes = append(total.Episodes, analysis.Episodes...)
	}
	var candidates []opportunity.Candidate
	kept := s.selectTheses(found, latest.Close)
	total.Setups = total.Setups[:0:0]
	for _, p := range kept {
		candidates = append(candidates, p.candidate)
		total.Setups = append(total.Setups, p.setup)
	}
	return total, candidates
}

// selectTheses keeps one candidate per thesis: the same direction and gaps that overlap, found on different frames, are one thesis, decided by
// strategyutil.PreferHigherTimeframe (higher frame, then more stars, then the nearer entry). The ones it drops are counted as duplicate_thesis. A frame's own
// candidates are never merged with each other (that is resolve's per-direction rule).
func (s *Strategy) selectTheses(found []published, price float64) []published {
	rank := func(p published) strategyutil.ThesisRank {
		stars := 0
		if p.candidate.DetectorConfluence != nil {
			stars = p.candidate.DetectorConfluence.SelectedStars
		}
		return strategyutil.ThesisRank{Timeframe: p.frame, Stars: stars, EntryDistance: math.Abs(price - (p.setup.EntryLow+p.setup.EntryHigh)/2)}
	}
	same := func(a, b published) bool {
		return a.frame != b.frame && a.setup.Direction == b.setup.Direction && a.setup.Gap.Low <= b.setup.Gap.High && b.setup.Gap.Low <= a.setup.Gap.High
	}
	dropped := make([]bool, len(found))
	for i := range found {
		for j := i + 1; j < len(found); j++ {
			if dropped[i] || dropped[j] || !same(found[i], found[j]) {
				continue
			}
			loser := j
			if strategyutil.PreferHigherTimeframe(rank(found[j]), rank(found[i])) {
				loser = i
			}
			dropped[loser] = true
			p := found[loser]
			s.refuse(fmt.Sprintf("%s|%s|%d", p.frame, p.setup.Gap.ID, p.setup.ConfirmedAt), p.frame, ReasonDuplicateThesis)
		}
	}
	var out []published
	for i, p := range found {
		if !dropped[i] {
			out = append(out, p)
		}
	}
	return out
}

// factors scores the shared confluence rubric from MEASURED facts: the touches the
// inverted gap really received, the rejection wick and inversion force actually
// observed, the engine's structural direction, its higher-timeframe read and the
// session liquidity the move swept.
func (s *Strategy) factors(ctx *analysiscontext.MarketContext, m5 *analysiscontext.TimeframeContext, setup Setup) confluence.Factors {
	structural := false
	if m5.Legacy != nil {
		structural = (setup.Direction == market.Buy && m5.Legacy.Structure == "up") || (setup.Direction == market.Sell && m5.Legacy.Structure == "down")
	}
	return confluence.Factors{
		HTFAligned:          ctx.Legacy != nil && ctx.Legacy.AlignedWithHTF(setup.Direction),
		Touches:             setup.Retest.Touches,
		WickRejection:       setup.WickRejection && setup.Rejected, // a wick that is not part of a rejecting candle is not rejection evidence
		DisplacementGrade:   setup.Inversion.DisplacementATR >= s.cfg.DisplacementGradeATR,
		StructuralAgreement: structural,
		SessionContext:      s.sessionSweep(ctx, setup),
	}
}

// sessionSweep is the measured session context: a finalized session, previous-day or
// previous-week level that supports the trade was swept and reclaimed during the move that
// built the setup, from the gap's first candle up to the candle BEFORE the retest touch. A
// sweep before the gap existed, one that was not reclaimed, and one on the retest itself (that
// wick IS the rejection, already credited as such) are not session evidence for this inversion.
// The frozen detectors set the factor on every decision.
func (s *Strategy) sessionSweep(ctx *analysiscontext.MarketContext, setup Setup) bool {
	d, ok := strategyutil.NewLegacyDetector(ctx, market.M5, setup.Direction, s.detector)
	if !ok {
		return false
	}
	return d.SessionSweepBetween(setup.Gap.FormedAt-2*periodSeconds(setup.Frame), setup.Retest.TouchTime-m5Seconds)
}

func (s *Strategy) candidate(ctx *analysiscontext.MarketContext, m5 *analysiscontext.TimeframeContext, setup Setup) (opportunity.Candidate, bool) {
	factors := s.factors(ctx, m5, setup)
	score := confluence.Evaluate(confluence.ZoneQuality{}, factors, s.detector.Confluence, 0)
	if score.SelectedStars < s.detector.ConfluenceFloor {
		return opportunity.Candidate{}, false
	}
	side := strings.ToLower(string(setup.Direction))
	thesis := fmt.Sprintf("technique:ifvg:%s:%s:%d", side, setup.Gap.ID, setup.Inversion.Time)

	evidence := []string{"m5_ifvg_gap", "m5_ifvg_inversion_confirmed", "m5_ifvg_retest"}
	if setup.Rejected { // the rejection evidence is published only when a rejecting candle showed it
		evidence = append(evidence, "m5_ifvg_rejection_confirmed")
	} else {
		evidence = append(evidence, strategyutil.CandleConfirmationOptionalEvidence)
	}
	if factors.DisplacementGrade {
		evidence = append(evidence, "displacement_grade")
	}
	if factors.HTFAligned {
		evidence = append(evidence, "htf_aligned")
	}
	if factors.StructuralAgreement {
		evidence = append(evidence, "structural_agreement")
	}
	if factors.SessionContext {
		evidence = append(evidence, "session_liquidity_swept")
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

	measurements := map[string]float64{
		"gap_width_atr":              setup.Gap.WidthATR,
		"origin_displacement_atr":    setup.Gap.OriginBodyATR,
		"inversion_body_ratio":       setup.Inversion.BodyRatio,
		"inversion_close_strength":   setup.Inversion.CloseStrength,
		"inversion_displacement_atr": setup.Inversion.DisplacementATR,
		"inversion_close_beyond_atr": setup.Inversion.CloseBeyondATR,
		"bars_gap_to_inversion":      float64(setup.Inversion.BarsFromGap),
		"retest_age_bars":            float64(setup.Retest.BarsAfterInversion),
		"retest_penetration_atr":     setup.Retest.PenetrationATR,
		"rejection_strength":         setup.Retest.CloseStrength,
		"rejection_wick_ratio":       setup.Retest.WickRatio,
		"rejection_body_ratio":       setup.Retest.BodyRatio,
		"retest_touches":             float64(setup.Retest.Touches),
		"target_room_r":              setup.RewardRisk,
		"target_room_atr":            setup.TargetRoomATR,
		"zone_integrity":             setup.ZoneIntegrity,
		"technical_risk_pips":        setup.RiskPips,
		// PR-MATH1: every threshold the setup was judged by, resolved, in pips and in the ATR it was resolved on.
		"threshold_gap_pips": setup.Gap.MinimumWidth.Pips, "threshold_gap_atr": setup.Gap.MinimumWidth.ATR,
		"threshold_break_pips": setup.Inversion.Break.Pips, "threshold_break_atr": setup.Inversion.Break.ATR,
		"threshold_role_flip_fail_pips": setup.Inversion.RoleFlipFail.Pips, "threshold_role_flip_fail_atr": setup.Inversion.RoleFlipFail.ATR,
		"threshold_retest_touch_pips": setup.Inversion.RetestTouch.Pips, "threshold_retest_touch_atr": setup.Inversion.RetestTouch.ATR,
		"threshold_entry_tolerance_pips": setup.EntryTolerance.Pips, "threshold_entry_tolerance_atr": setup.EntryTolerance.ATR,
		"threshold_entry_width_cap_pips": setup.EntryWidthCap.Pips, "threshold_entry_width_cap_atr": setup.EntryWidthCap.ATR,
		"confluence_stars": float64(score.SelectedStars),
	}
	// structure_alignment is published only when the engine has a structural read:
	// an unavailable fact is left out, never filled with a neutral value.
	if m5.Legacy != nil && (m5.Legacy.Structure == "up" || m5.Legacy.Structure == "down") {
		measurements["structure_alignment"] = 0
		if factors.StructuralAgreement {
			measurements["structure_alignment"] = 1
		}
	}
	model := quality.New(QualityModel)
	for name, value := range measurements {
		model.Measure(name, value)
	}
	qc := qualityContext{htfAligned: factors.HTFAligned}
	if m5.Legacy != nil {
		qc.bars, qc.localTrend = m5.Legacy.Bars, m5.Legacy.Structure
	}
	if d, ok := strategyutil.NewLegacyDetector(ctx, market.M5, setup.Direction, s.detector); ok {
		qc.choch = setupCHoCH(d, setup)
		qc.price = d.Price
	}
	reference := setup.EntryHigh
	if setup.Direction == market.Sell {
		reference = setup.EntryLow
	}
	qc.effectiveRisk = s.budget.EffectiveRisk(reference, setup.Stop)
	s.score(model, setup, qc)
	pattern := "strong_reclaim"
	if setup.WickRejection {
		pattern = "wick_rejection"
	}
	candidate, err := strategyutil.Candidate(strategyutil.CandidateSpec{
		ID: string(ID), Version: Version,
		SetupKey: fmt.Sprintf("ifvg:%s:%s:%d:%d:%d", side, setup.Gap.ID, setup.Inversion.Time, setup.Retest.TouchTime, setup.ConfirmedAt),
		Symbol:   ctx.Symbol, Direction: setup.Direction,
		EntryLow: setup.EntryLow, EntryHigh: setup.EntryHigh,
		Invalidation: setup.Stop, InvalidationLabel: "ifvg_inversion_failed",
		Target: setup.Target, TargetLabel: "opposing_structure",
		Evidence: evidence,
		// Overall is the mean of the score_* dimensions (QualityModel); the confluence stars stay in DetectorConfluence as a diagnostic.
		Quality:  opportunity.StrategyQuality{Overall: model.Overall(), Components: model.Components()},
		FormedAt: setup.Inversion.Time, ConfirmedAt: setup.ConfirmedAt,
		ExpiryHours: s.cfg.ExpiryHours, Fingerprint: s.fingerprint,
	})
	if err != nil {
		return opportunity.Candidate{}, false
	}
	// The persistent identity of the thesis is the inverted gap: a later
	// confirmation of the same retest is the same thesis.
	candidate.StructuralID = thesis
	// A setup found on M15 or H1 stands on that frame's inverted gap: a close of THAT frame beyond the gap's far edge withdraws it (the engine's structure-close rule,
	// structure_close_buffer_atr). An M5 setup keeps v3's lifetime (expiry and its own invalidation), so the rollback is exact.
	if setup.Frame != "" && setup.Frame != market.M5 {
		candidate.StructureTimeframe = setup.Frame
		candidate.Structure = &opportunity.StructureZone{Timeframe: setup.Frame, Low: setup.Gap.Low, High: setup.Gap.High, FormedAt: setup.Gap.FormedAt}
	}
	if setup.Rejected {
		candidate.Reaction = &opportunity.ReactionConfirmation{
			ZoneID: thesis, TouchBarTime: setup.Retest.TouchTime, ConfirmationBarTime: setup.ConfirmedAt,
			ReactionType: "rejection", Pattern: pattern,
		}
	}
	candidate.DetectorConfluence = confluenceContext(score)
	return candidate, true
}

// setupCHoCH reports whether the engine's frame broke character in the trade's direction on a bar that belongs to this setup: after the inversion candle and no later
// than the rejection candle. A break before the inversion happened in the move that made the gap, and one ON the inversion candle is the inversion itself, which
// inversion_strength already credits; the window the earlier rule used (the last reaction_lookback_bars before the decision bar) credited both.
func setupCHoCH(d *strategyutil.LegacyDetector, setup Setup) bool {
	wanted := "down"
	if setup.Direction == market.Buy {
		wanted = "up"
	}
	for _, brk := range d.Frame.Breaks {
		if brk.Kind != "CHoCH" || brk.Direction != wanted || brk.Index < 0 || brk.Index >= len(d.Frame.Bars) {
			continue
		}
		if t := d.Frame.Bars[brk.Index].Time; t >= setup.Inversion.Time+periodSeconds(setup.Frame) && t <= setup.ConfirmedAt {
			return true
		}
	}
	return false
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
