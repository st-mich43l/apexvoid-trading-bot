// Package confluencezone implements Confluence Zone v3: the one compositional
// strategy. It trades a price region that at least minimum_facts genuinely
// independent, already-canonical structures support at the same time, after a
// measured directional rejection of that region. It never invokes another
// strategy and never suppresses one: the structures are neutral zone-chain
// instances, read as facts.
//
// The contract differs from the frozen Python publisher v2 replaced (see
// docs/strategies/confluence-zone-v3-technical-spec.md):
//
//   - two labels are not two facts: structures cut from one displacement, one gap
//     or one inversion are one source (internal/structuralconfluence);
//   - the entry region is where the independent structures overlap, not the union
//     of their bands, and the reaction must interact with that region;
//   - a structure counts only if it was confirmable before the touch candle
//     opened, so one created by the reacting candle (or later) never counts;
//   - the confirmation is measured from the candle (wick, close, displacement,
//     sweep depth) and every quality factor reports a real measurement;
//   - the stop sits beyond the supporting structures and the reaction's own
//     adverse extreme, is refused when it exceeds the execution envelope, and is
//     never tightened;
//   - the target is the nearest opposing liquidity with room, never a made-up
//     reward:risk.
package confluencezone

import (
	"fmt"
	"strings"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/quality"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/techniquezone"
)

const ID strategy.StrategyID = "confluence_zone"

// Version is the technical contract version. v3 replaced the Python-parity v2; v5 reads the structures on M5, M15 and H1 and publishes on a confirmed reaction only.
const Version = "v6"

const periodSeconds = 300 // the strategy reads M5

type Strategy struct {
	mu          sync.Mutex
	refusals    map[strategy.Refusal]int64
	cfg         Config
	legacy      strategyutil.LegacyDetectorSettings
	fingerprint string
}

// ParseConfig reads the Confluence Zone parameters; exported so replay and
// certification tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func New(c strategy.Config) (strategy.Strategy, error) {
	if c.ID != ID {
		return nil, fmt.Errorf("confluencezone: wrong ID")
	}
	cfg, err := parseConfig(c.Parameters)
	if err != nil {
		return nil, err
	}
	legacy, err := strategyutil.ParseLegacyDetectorSettings(c.Parameters)
	if err != nil {
		return nil, err
	}
	return &Strategy{cfg: cfg, legacy: legacy, fingerprint: strategyutil.Fingerprint(string(c.ID), c.Version, c.Parameters)}, nil
}

// countRefusals counts every considered setup the detector did not publish, by its own reason code and the frame the zone lives on (strategy.RefusalReporter).
func (s *Strategy) countRefusals(pool *pooledFacts, analysis Analysis) {
	if len(analysis.Rejections) == 0 {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.refusals == nil {
		s.refusals = map[strategy.Refusal]int64{}
	}
	for _, r := range analysis.Rejections {
		if r.Reason == ReasonNoTouch { // a region price has not reached is not a refused setup
			continue
		}
		tf := pool.zoneFrame(r.FactIDs)
		if tf == "" {
			tf = market.M5
		}
		s.refusals[strategy.Refusal{Reason: r.Reason, Timeframe: tf}]++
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

func (s *Strategy) ID() strategy.StrategyID                { return ID }
func (s *Strategy) RequiredTimeframes() []market.Timeframe { return []market.Timeframe{market.M5} }

// Evaluate emits the resting overlap observations and, separately, the confirmed
// reactions. Only a confirmed reaction carries a Reaction, which the execution
// adapter requires; a resting observation is never executable.
func (s *Strategy) Evaluate(ctx *analysiscontext.MarketContext) []opportunity.Candidate {
	_, candidates := s.Analyze(ctx)
	return candidates
}

// Analyze is Evaluate plus the full technical account: the structures, the
// supported regions, and the reason every considered setup was not published.
func (s *Strategy) Analyze(ctx *analysiscontext.MarketContext) (Analysis, []opportunity.Candidate) {
	if ctx == nil {
		return Analysis{}, nil
	}
	d, ok := strategyutil.NewLegacyDetectorForFrame(ctx, market.M5, s.legacy)
	if !ok {
		return Analysis{}, nil
	}
	frame := d.Frame
	// The structures are read as facts independent of the current candle and of where
	// price is now: every instance not spent, invalidated, mis-sized or filled, judged
	// on the candles before the one a reaction touched (StructuralInstancesAsOf). A
	// structure the reacting candle swept, filled or closed through is therefore still
	// the structure it was, and the supporting set of one confirmation cannot change
	// between two evaluations. (The frozen publishers' Techniques also require price
	// to be at the zone this moment, and are judged on the present.)
	//
	// v5: the structures of every structure frame (M5, M15, H1) are pooled, each read on its own closed bars; the touch and the confirming candle stay on M5.
	sources := s.frameSources(ctx, d)
	if len(sources) == 0 {
		return Analysis{}, nil
	}
	pool := newPooledFacts(frame.Bars, sources)
	now := pool.at(len(frame.Bars))
	analysis := Detect(s.cfg, Input{
		Bars: frame.Bars, ATR: d.ATR, PeriodSeconds: periodSeconds, Facts: now, Pools: frame.Pools, Swings: frame.Swings,
		FactsAt: pool.at, HigherFrame: pool.higherFrame,
	})
	s.countRefusals(pool, analysis)

	var candidates []opportunity.Candidate
	for _, resting := range analysis.Resting {
		if candidate, ok := s.restingCandidate(ctx, d, analysis, resting); ok {
			candidates = append(candidates, candidate)
		}
	}
	for _, direction := range []market.Direction{market.Buy, market.Sell} {
		var best *built
		for _, setup := range analysis.Setups {
			if setup.Direction != direction {
				continue
			}
			b, reason := s.build(ctx, d, setup, pool.zoneFrame(setup.Region.Support))
			if reason != "" {
				analysis.Rejections = append(analysis.Rejections, Rejection{
					Direction: direction, Reason: reason, EpisodeID: setup.Region.EpisodeID, Low: setup.Region.Low, High: setup.Region.High,
					TouchTime: setup.TouchTime, ConfirmTime: setup.ConfirmTime, FactIDs: setup.Region.Support,
				})
				continue
			}
			if best == nil || b.score.SelectedStars > best.score.SelectedStars {
				best = &b
			}
		}
		if best != nil {
			candidates = append(candidates, best.candidate)
		}
	}
	return analysis, candidates
}

type built struct {
	candidate opportunity.Candidate
	score     confluence.Score
}

// factors scores the shared confluence rubric from MEASURED facts only: the
// touches the supporting structures really took, the wick and displacement the
// confirming candle really showed, the engine's own structural direction and
// its higher-timeframe read. Nothing is true because a candidate was emitted.
func (s *Strategy) factors(d *strategyutil.LegacyDetector, setup Setup) confluence.Factors {
	structural := (setup.Direction == market.Buy && d.Frame.Structure == "up") || (setup.Direction == market.Sell && d.Frame.Structure == "down")
	bodyATR := setup.Reaction.BodyRatio * setup.Reaction.RangeATR
	return confluence.Factors{
		HTFAligned:          d.HTFAligned(),
		Touches:             setup.MaxSourceTouches,
		WickRejection:       setup.Reaction.Pattern != "" && setup.Reaction.WickRatio >= s.cfg.RejectionWickRatio,
		DisplacementGrade:   bodyATR >= s.cfg.DisplacementGradeATR,
		StructuralAgreement: structural,
		CHoCH:               d.RecentCHoCH(s.cfg.ReactionLookback),
	}
}

func (s *Strategy) build(ctx *analysiscontext.MarketContext, base *strategyutil.LegacyDetector, setup Setup, frame market.Timeframe) (built, string) {
	d := base.WithDirection(setup.Direction)
	side := "demand"
	if setup.Direction == market.Sell {
		side = "supply"
	}
	zone := techniquezone.Zone{Bottom: setup.EntryLow, Top: setup.EntryHigh, Side: side, Source: "confluence", BreakIndex: -1, Score: setup.RegionScore, Touches: setup.MaxSourceTouches}
	level := d.ZoneKey(zone)
	if !d.LevelValid(level) || !d.EntryValid(zone) {
		return built{}, ReasonLevelOrEntryInvalid
	}
	factors := s.factors(d, setup)
	result := d.Finish(level, zone, factors, "", nil, nil)
	if result == nil {
		return built{}, ReasonConfluenceFloor
	}
	score := result.Confluence

	measurements := map[string]float64{
		"independent_fact_count":         float64(setup.IndependentFacts),
		"independent_source_count":       float64(len(setup.Region.Groups)),
		"source_dependency_count":        float64(setup.DependencyCount),
		"overlap_width_atr":              setup.OverlapWidthATR,
		"overlap_width_pips":             setup.OverlapWidthPips,
		"threshold_overlap_pips":         setup.MinimumOverlapPips,
		"threshold_overlap_atr":          setup.MinimumOverlapPips * s.cfg.PipSize / setup.ATR,
		"threshold_sweep_pips":           setup.SweepThresholdPips,
		"threshold_sweep_atr":            setup.SweepThresholdPips * s.cfg.PipSize / setup.ATR,
		"threshold_entry_width_cap_pips": setup.EntryWidthCapPips,
		"threshold_entry_width_cap_atr":  setup.EntryWidthCapPips * s.cfg.PipSize / setup.ATR,
		"overlap_integrity":              setup.OverlapIntegrity,
		"source_integrity":               setup.SourceIntegrity,
		"source_age_bars":                setup.SourceAgeBars,
		"reaction_freshness_bars":        float64(setup.Freshness),
		"rejection_wick_ratio":           setup.Reaction.WickRatio,
		"rejection_close_strength":       setup.Reaction.CloseStrength,
		"displacement_strength":          setup.Reaction.BodyRatio * setup.Reaction.RangeATR,
		"reclaim_depth_atr":              setup.Reaction.ReclaimDepthATR,
		"sweep_depth_atr":                setup.Reaction.SweepDepthATR,
		"target_room_r":                  setup.RewardRisk,
		"technical_reward_risk":          setup.TechnicalRewardRisk,
		"target_room_atr":                setup.TargetRoomATR,
		"technical_risk_pips":            setup.RiskPips,
		"deep_entry_pips":                setup.DeepEntryPips,
		"confluence_stars":               float64(score.SelectedStars),
	}
	// A fact the engine cannot read is left out, never filled with a neutral value.
	if d.Frame.Structure == "up" || d.Frame.Structure == "down" {
		measurements["structural_alignment"] = boolValue(factors.StructuralAgreement)
	}
	if d.Read.HTFBias == "up" || d.Read.HTFBias == "down" {
		measurements["htf_alignment"] = boolValue(factors.HTFAligned)
	}

	model := quality.New(QualityModel)
	for name, value := range measurements {
		model.Measure(name, value)
	}
	room := s.qualityRoom(ctx, setup)
	scoreQuality(model, setup, d, d.RecentCHoCH(s.cfg.ReactionLookback), factors.HTFAligned, s.cfg.ReactionLookback, room, s.cfg.PipSize)

	direction := strings.ToLower(string(setup.Direction))
	evidence := []string{"m5_distinct_zone_overlap", "m5_confluence_independent_facts"}
	// A touch-only setup (optional candle confirmation) claims no reaction: the evidence code and the Reaction below are published only when the
	// candle measured as a rejection.
	rejected := setup.Reaction.Pattern != ""
	if rejected {
		evidence = append(evidence, "m5_confluence_reaction")
	} else {
		evidence = append(evidence, strategyutil.CandleConfirmationOptionalEvidence)
	}
	if setup.DeepEntry {
		evidence = append(evidence, strategyutil.StopBudgetDeepEntryEvidence)
	}
	if frame != "" && frame != market.M5 {
		evidence = append(evidence, "structure_tf_"+strings.ToLower(string(frame)))
	}
	candidate, err := strategyutil.Candidate(strategyutil.CandidateSpec{
		ID: string(ID), Version: Version,
		SetupKey: setupKey(setup),
		Symbol:   ctx.Symbol, Direction: setup.Direction,
		EntryLow: setup.EntryLow, EntryHigh: setup.EntryHigh,
		Invalidation: setup.Stop, InvalidationLabel: "confluence_overlap_failed",
		Target: setup.Target, TargetLabel: "nearest_opposing_liquidity",
		Evidence: evidence,
		// Overall is the mean of the score_* dimensions (QualityModel); the confluence stars stay in DetectorConfluence as a diagnostic.
		Quality:  opportunity.StrategyQuality{Overall: model.Overall(), Components: model.Components()},
		FormedAt: setup.TouchTime, ConfirmedAt: setup.ConfirmTime,
		ExpiryHours: s.cfg.ExpiryHours, Fingerprint: s.fingerprint,
	})
	if err != nil {
		return built{}, "candidate_invalid:" + direction
	}
	// The persistent identity of the thesis is the confluence episode (the side
	// and the structures that support it), not the bar that confirmed it: a
	// re-confirmation of the same episode is the same thesis.
	candidate.StructuralID = setup.Region.EpisodeID
	// A zone whose lowest supporting structure lives on M15 or H1 stands on that frame: a close of THAT frame beyond the overlap's far edge withdraws it (the engine's
	// structure-close rule, structure_close_buffer_atr). An M5 zone keeps v4's lifetime (expiry and its own invalidation), so the rollback is exact.
	if frame != "" && frame != market.M5 {
		candidate.StructureTimeframe = frame
		candidate.Structure = &opportunity.StructureZone{Timeframe: frame, Low: setup.Region.Low, High: setup.Region.High, FormedAt: setup.TouchTime}
	}
	if rejected {
		candidate.Reaction = &opportunity.ReactionConfirmation{
			ZoneID: setup.Region.EpisodeID, TouchBarTime: setup.TouchTime, ConfirmationBarTime: setup.ConfirmTime,
			ReactionType: "rejection", Pattern: setup.Reaction.Pattern,
		}
	}
	candidate.DetectorConfluence = result.ConfluenceContext()
	return built{candidate: candidate, score: score}, ""
}

// setupKey is the identity of a confirmed opportunity: the side and the confirming
// candle. One confirmation is one reaction however many touches of the region it
// has and however the structures supporting it are counted at the moment of the
// evaluation (a touch two candles back and the confirming candle itself can see
// slightly different supports for the same price band), and at most one candidate
// per direction is published, so the identity must not move with the episode that
// happens to be selected; keying it on the episode published one confirmation under
// two opportunity IDs on real GBPUSD data. The episode stays the thesis identity
// (StructuralID), shared with the resting observation of the same region.
func setupKey(setup Setup) string {
	return fmt.Sprintf("confluence:%s:%d", strings.ToLower(string(setup.Direction)), setup.ConfirmTime)
}

func (s *Strategy) restingCandidate(ctx *analysiscontext.MarketContext, d *strategyutil.LegacyDetector, analysis Analysis, r Resting) (opportunity.Candidate, bool) {
	bar, ok := strategyutil.LastBar(ctx, market.M5)
	if !ok {
		return opportunity.Candidate{}, false
	}
	formed := int64(0)
	for _, f := range analysis.Facts {
		for _, id := range r.Region.Support {
			if f.ID == id && f.FormedAt > formed {
				formed = f.FormedAt
			}
		}
	}
	if formed == 0 || formed > bar.Time {
		formed = bar.Time
	}
	rest := quality.New(QualityModel)
	rest.Score("source_breadth", quality.Ramp(float64(r.Region.MinGroups), 1, 4))
	rest.Score("overlap_precision", quality.Peak(r.Region.Width()/r.ATR, 0.1, 0.3, 1.2, 3))
	rest.Measure("independent_fact_count", float64(r.Region.MinGroups))
	rest.Measure("overlap_width_atr", r.Region.Width()/r.ATR)
	candidate, err := strategyutil.Candidate(strategyutil.CandidateSpec{
		ID: string(ID), Version: Version, SetupKey: "confluence:overlap:" + r.Region.EpisodeID,
		Symbol: ctx.Symbol, Direction: r.Direction, EntryLow: r.EntryLow, EntryHigh: r.EntryHigh,
		Invalidation: r.Stop, InvalidationLabel: "confluence_overlap_failed", Target: r.Target, TargetLabel: "nearest_opposing_liquidity",
		// A resting observation claims no reaction: its evidence is the overlap of
		// independent structures only.
		Evidence: []string{"m5_distinct_zone_overlap", "m5_confluence_independent_facts"},
		Quality:  opportunity.StrategyQuality{Overall: rest.Overall(), Components: rest.Components()},
		FormedAt: formed, ConfirmedAt: bar.Time, ExpiryHours: s.cfg.ExpiryHours, Fingerprint: s.fingerprint,
	})
	if err != nil {
		return opportunity.Candidate{}, false
	}
	candidate.StructuralID = r.Region.EpisodeID
	return candidate, true
}

func boolValue(v bool) float64 {
	if v {
		return 1
	}
	return 0
}
