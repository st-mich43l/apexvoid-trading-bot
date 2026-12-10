// Package htfswing implements the XAU higher-timeframe swing plan: a D1 bias, an H4 point of interest, an M30 trigger and entry zone, and an M5 confirmation,
// traded on the technical stop and the technical targets the charts give, not on the intraday book's 50-70 pip envelope or fixed 1R-4R ladder.
//
// Each stage reads closed candles only and relates frames by time, never by slice position. The strategy is stateless: every evaluation recomputes the whole
// chain from the candles in the market context, so a replay, a restart and the live engine decide identically. See docs/strategies/htf-swing.md.
package htfswing

import (
	"fmt"
	"sort"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

const ID strategy.StrategyID = "htf_swing"

// Version is the technical contract version.
const Version = "v1"

// endedRetention is how long an ended setup is still reported (with its reason), so a consumer that missed the moment it ended can still close its card.
const endedRetention = int64(24 * 3600)

type Strategy struct {
	cfg         Config
	fingerprint string

	mu       sync.Mutex
	refusals map[strategy.Refusal]int64
	counted  map[string]struct{}
	// reported is the last stage seen of every live point of interest; ended the ones that stopped being live, with their reason.
	reported map[string]opportunity.SwingContext
	ended    map[string]opportunity.SwingContext
	stages   []opportunity.SwingContext
	staged   bool
	// events are the funnel facts of the last day (touches, confirmations, refusals), keyed so each is reported once; at is the bar being evaluated.
	events map[string]opportunity.SwingEvent
	at     int64
}

const (
	maxCountedRefusals = 4096
	maxEvents          = 512
)

// refusalTimeframe labels every refusal of the strategy: its structure frame is H4.
const refusalTimeframe = market.H4

// ParseConfig reads the strategy's parameters; exported so replay and certification tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func New(c strategy.Config) (strategy.Strategy, error) {
	if c.ID != ID {
		return nil, fmt.Errorf("htf_swing: wrong ID")
	}
	cfg, err := parseConfig(c.Parameters)
	if err != nil {
		return nil, err
	}
	return &Strategy{
		cfg: cfg, fingerprint: strategyutil.Fingerprint(string(c.ID), c.Version, c.Parameters),
		reported: map[string]opportunity.SwingContext{}, ended: map[string]opportunity.SwingContext{},
	}, nil
}

func (s *Strategy) ID() strategy.StrategyID { return ID }

// RequiredTimeframes are the four frames the chain reads. The registry calls EvaluateClosed for each of them, but the strategy decides only on a closed M30 or M5.
func (s *Strategy) RequiredTimeframes() []market.Timeframe {
	return []market.Timeframe{market.D1, market.H4, market.M30, market.M5}
}

// Evaluate is the answer for every frame at once: as of the latest closed M5.
func (s *Strategy) Evaluate(ctx *context.MarketContext) []opportunity.Candidate {
	return s.EvaluateClosed(ctx, market.M5)
}

// EvaluateClosed decides on a closed M30 (the D1/H4/M30 stages, which move the plan and thread cards) or a closed M5 (the M5 execution stage, the only one that
// can publish an executable opportunity). A closed D1 or H4 bar changes nothing until the next M30 closes.
func (s *Strategy) EvaluateClosed(ctx *context.MarketContext, closed market.Timeframe) []opportunity.Candidate {
	if ctx == nil || (closed != market.M30 && closed != market.M5) || !s.cfg.appliesTo(ctx.Symbol) {
		return nil
	}
	var candidates []opportunity.Candidate
	current := map[string]opportunity.SwingContext{}
	endReasons := map[string]endNote{}
	var now int64
	for _, buy := range []bool{true, false} {
		v := newView(ctx, buy, s.cfg)
		if v == nil {
			continue
		}
		now = v.m5.closeTime(len(v.m5.bars) - 1)
		s.mu.Lock()
		s.at = now
		s.mu.Unlock()
		r := s.analyze(v, closed == market.M5)
		for id, stage := range r.stages {
			current[id] = stage
		}
		for id, note := range r.ended {
			endReasons[id] = note
		}
		candidates = append(candidates, r.candidates...)
		if r.d1Flipped {
			s.endAllOfSide(v, current, endReasons, now, ReasonD1BiasFlipped)
		} else if r.sideEnd != "" {
			s.endAllOfSide(v, current, endReasons, now, r.sideEnd)
		}
	}
	s.track(current, endReasons, now)
	return candidates
}

type endNote struct {
	reason string
	at     int64
}

// endAllOfSide marks every reported point of interest of a side whose chain stopped for a reason that ends the plan (the D1 bias flipped, the H4 zone was closed
// through or mitigated) as ended by that reason. A side has one point of interest at a time (the one the last H4 break originated).
func (s *Strategy) endAllOfSide(v *view, current map[string]opportunity.SwingContext, notes map[string]endNote, now int64, reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	want := string(market.Buy)
	if !v.buy {
		want = string(market.Sell)
	}
	for id, last := range s.reported {
		if last.Direction == want {
			if _, live := current[id]; !live {
				notes[id] = endNote{reason: reason, at: now}
			}
		}
	}
}

type result struct {
	stages     map[string]opportunity.SwingContext
	ended      map[string]endNote
	candidates []opportunity.Candidate
	d1Flipped  bool
	// sideEnd is set when the point of interest of this side is gone for a reason that ends a plan (h4_poi_invalidated, h4_poi_mitigated).
	sideEnd string
}

func (s *Strategy) refuse(reason, id string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.record(opportunity.SwingEventRefused, reason, id)
	if s.counted == nil || len(s.counted) > maxCountedRefusals {
		s.counted = map[string]struct{}{}
	}
	key := reason + "|" + id
	if _, seen := s.counted[key]; seen {
		return
	}
	s.counted[key] = struct{}{}
	if s.refusals == nil {
		s.refusals = map[strategy.Refusal]int64{}
	}
	s.refusals[strategy.Refusal{Reason: reason, Timeframe: refusalTimeframe}]++
}

// record keeps one funnel event; the caller holds the lock.
func (s *Strategy) record(kind, reason, id string) {
	key := kind + "|" + reason + "|" + id
	if _, known := s.events[key]; known || len(s.events) >= maxEvents {
		return
	}
	if s.events == nil {
		s.events = map[string]opportunity.SwingEvent{}
	}
	s.events[key] = opportunity.SwingEvent{Kind: kind, Key: key, Reason: reason, At: s.at}
}

func (s *Strategy) observe(kind, id string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.record(kind, "", id)
}

// TakeRefusals returns the refusals counted since the last call and resets them (strategy.RefusalReporter).
func (s *Strategy) TakeRefusals() map[strategy.Refusal]int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := s.refusals
	s.refusals = nil
	return out
}

// TakeSwingStages returns the stage of every live point of interest (armed or m30_setup) and every recently ended one as of the last evaluation, with the
// funnel events of the last day (strategy.SwingStageReporter). ok is false when no evaluation has run.
func (s *Strategy) TakeSwingStages() ([]opportunity.SwingContext, []opportunity.SwingEvent, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.staged {
		return nil, nil, false
	}
	out := s.stages
	s.stages, s.staged = nil, false
	events := make([]opportunity.SwingEvent, 0, len(s.events))
	for _, e := range s.events {
		events = append(events, e)
	}
	sort.Slice(events, func(i, j int) bool {
		if events[i].At != events[j].At {
			return events[i].At < events[j].At
		}
		return events[i].Key < events[j].Key
	})
	return out, events, true
}

// track records the stages of this evaluation, turns a point of interest that stopped being live into an ended stage with its reason, and forgets ended
// stages older than the retention.
func (s *Strategy) track(current map[string]opportunity.SwingContext, notes map[string]endNote, now int64) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for id, last := range s.reported {
		if _, live := current[id]; live {
			continue
		}
		note, known := notes[id]
		if !known {
			if last.Stage == opportunity.SwingStageArmed {
				// An armed plan only lost its arming (price moved away from the zone): no plan ended, nothing to tell. It is announced again if it re-arms.
				delete(s.reported, id)
				continue
			}
			note = endNote{reason: "no_longer_valid", at: now}
		}
		last.Stage, last.Reason, last.EndedAt = opportunity.SwingStageEnded, note.reason, note.at
		s.ended[id] = last
		delete(s.reported, id)
	}
	for id, stage := range current {
		s.reported[id] = stage
		delete(s.ended, id)
	}
	for id, e := range s.ended {
		if now-e.EndedAt > endedRetention {
			delete(s.ended, id)
		}
	}
	for key, e := range s.events {
		if now-e.At > endedRetention {
			delete(s.events, key)
		}
	}
	stages := make([]opportunity.SwingContext, 0, len(current)+len(s.ended))
	for _, stage := range current {
		stages = append(stages, stage)
	}
	for _, e := range s.ended {
		stages = append(stages, e)
	}
	sort.Slice(stages, func(i, j int) bool {
		if stages[i].POIID != stages[j].POIID {
			return stages[i].POIID < stages[j].POIID
		}
		return stages[i].Stage < stages[j].Stage
	})
	s.stages, s.staged = stages, true
}

func sideName(buy bool) string {
	if buy {
		return "buy"
	}
	return "sell"
}

func dirOf(buy bool) market.Direction {
	if buy {
		return market.Buy
	}
	return market.Sell
}

// analyze runs the whole chain for one side. executable is true on a closed M5, the only frame on which an executable opportunity can be published.
func (s *Strategy) analyze(v *view, executable bool) result {
	r := result{stages: map[string]opportunity.SwingContext{}, ended: map[string]endNote{}}
	side := sideName(v.buy)
	d1, reason := s.readD1(v)
	if reason != "" {
		s.refuse(reason, fmt.Sprintf("%s|%d", side, v.d1.last().Time))
		r.d1Flipped = true
		return r
	}
	last := len(v.m5.bars) - 1
	nowClose := v.m5.closeTime(last)
	p, reason := s.findPOI(v, d1, nowClose)
	if reason != "" {
		s.refuse(reason, fmt.Sprintf("%s|%d", side, v.h4.last().Time))
		if reason == ReasonH4POIInvalidated || reason == ReasonH4POIMitigated {
			r.sideEnd = reason
		}
		return r
	}
	poiID := fmt.Sprintf("htf_swing:poi:%s:%d", side, p.zone.Swing.Time)
	atrs, ok := s.atrs(v, d1, p)
	if !ok {
		return r
	}
	base := func(stage string) opportunity.SwingContext {
		return s.baseContext(v, stage, poiID, d1, p, atrs)
	}
	end := func(reason string, at int64) {
		s.refuse(reason, fmt.Sprintf("%s|%d", side, p.zone.Swing.Time))
		r.ended[poiID] = endNote{reason: reason, at: at}
	}
	t, status, reason := s.findTrigger(v, p)
	switch status {
	case triggerFailed:
		end(reason, nowClose)
		return r
	case triggerPending:
		if s.armed(v, p) {
			armed := base(opportunity.SwingStageArmed)
			s.addInView(v, &armed, p)
			r.stages[poiID] = armed
		}
		return r
	}
	// The M30 trigger formed: the entry zone, the stop and the targets are fixed from here.
	setupID := fmt.Sprintf("htf_swing:%s:%d:%d", side, p.zone.Swing.Time, t.chochTime)
	validUntil := t.chochClose + int64(s.cfg.EntryValidHours*3600)
	if nowClose > validUntil {
		end(ReasonSetupExpired, validUntil)
		return r
	}
	e, reason := s.buildEntry(v, p, t, d1)
	if reason != "" {
		s.refuse(reason, fmt.Sprintf("%s|%d|%d", side, p.zone.Swing.Time, t.chochTime))
		if reason != ReasonNoM30POI { // the zone may still be awaiting its swing's confirmation
			r.ended[poiID] = endNote{reason: reason, at: nowClose}
		} else {
			armed := base(opportunity.SwingStageArmed)
			s.addInView(v, &armed, p)
			r.stages[poiID] = armed
		}
		return r
	}
	v.asOf = t.chochClose
	targets, cands, reason := s.buildTargets(v, e, t.atr)
	v.asOf = 0
	if reason != "" {
		end2 := reason
		s.refuse(end2, fmt.Sprintf("%s|%d|%d", side, p.zone.Swing.Time, t.chochTime))
		r.ended[poiID] = endNote{reason: end2, at: nowClose}
		return r
	}
	scan := s.scanM5(v, t, e, targets[0].Price)
	for _, touch := range scan.touches {
		s.observe(opportunity.SwingEventM5Touch, fmt.Sprintf("%s|%d", setupID, touch))
	}
	for _, c := range scan.confirmations {
		s.observe(opportunity.SwingEventM5Confirmed, fmt.Sprintf("%s|%d", setupID, c.time))
	}
	for _, touch := range scan.noConfirmation {
		s.refuse(ReasonM5NoConfirmation, fmt.Sprintf("%s|%d|%d|%d", side, p.zone.Swing.Time, t.chochTime, touch))
	}
	switch scan.end {
	case episodeInvalidated:
		end(ReasonInvalidatedAfterTrigger, scan.endTime)
		return r
	case episodeRanAway:
		end(ReasonRanAway, scan.endTime)
		return r
	}
	stage := base(opportunity.SwingStageM30Setup)
	s.fillSetup(v, &stage, setupID, p, t, e, targets, cands, validUntil)
	r.stages[poiID] = stage
	if !executable || len(scan.confirmations) == 0 {
		return r
	}
	attempt := len(scan.confirmations)
	c := scan.confirmations[attempt-1]
	if c.index != last {
		return r // an earlier confirmation: published when it happened (or lapsed); only the bar just closed publishes
	}
	cand, reason := s.candidate(v, d1, p, t, e, targets, cands, c, attempt, validUntil, atrs, poiID, setupID)
	if reason != "" {
		s.refuse(reason, fmt.Sprintf("%s|%d|%d|%d", side, p.zone.Swing.Time, t.chochTime, c.time))
		return r
	}
	r.candidates = append(r.candidates, cand)
	return r
}

// atrs reads the four frames' ATRs; it fails closed when one is not available.
func (s *Strategy) atrs(v *view, d1 d1Read, p poi) (opportunity.SwingATR, bool) {
	m30, ok30 := v.m30.atrLast()
	m5, ok5 := v.m5.atrLast()
	if !ok30 || !ok5 {
		return opportunity.SwingATR{}, false
	}
	return opportunity.SwingATR{D1: d1.atr, H4: p.atr, M30: m30, M5: m5}, true
}

// baseContext is the analysis every stage carries: the D1 bias and the H4 point of interest.
func (s *Strategy) baseContext(v *view, stage, poiID string, d1 d1Read, p poi, atrs opportunity.SwingATR) opportunity.SwingContext {
	rangeLow, rangeHigh := v.band(d1.rangeLow, d1.rangeHigh)
	pd := d1.pd
	if !v.buy {
		pd = 1 - pd // reported as the position in the real range: 0 at its low, 1 at its high
	}
	bias := "bullish"
	if !v.buy {
		bias = "bearish"
	}
	pLow, pHigh := v.band(p.zone.Low, p.zone.High)
	prox, dist := v.out(p.zone.Proximal), v.out(p.zone.Distal)
	ctx := opportunity.SwingContext{
		Stage: stage, Direction: string(dirOf(v.buy)), POIID: poiID, ATR: atrs,
		D1: opportunity.SwingD1{
			Bias: bias, BreakLevel: v.out(d1.brk.level), BreakTime: d1.brk.time, Protected: v.out(d1.protected),
			RangeLow: rangeLow, RangeHigh: rangeHigh, PD: pd,
		},
		H4: opportunity.SwingH4{
			Low: pLow, High: pHigh, Proximal: prox, Distal: dist, Strength: p.zone.Strength.String(), AnchorTime: p.zone.Swing.Time,
			BreakLevel: v.out(p.brk.level), BreakTime: p.brk.time,
		},
	}
	if draw, ok := v.d1Draw(d1.lastClose); ok {
		ctx.D1.Draw = &opportunity.SwingLevel{Price: v.out(draw.price), Label: draw.label, Source: draw.source, Frame: string(draw.frame)}
	}
	return ctx
}

// addInView puts the plan-card facts of an armed point of interest on the context: the invalidation (an H4 close beyond the distal edge) and the nearest
// objectives in view (no R yet: the entry is not fixed).
func (s *Strategy) addInView(v *view, ctx *opportunity.SwingContext, p poi) {
	ctx.Invalidation = ctx.H4.Distal
	levels := v.resting(p.zone.High)
	for i, l := range levels {
		if i >= 2 {
			break
		}
		ctx.Targets = append(ctx.Targets, opportunity.SwingTarget{Price: v.out(l.price), Label: l.label, Source: l.source, Frame: string(l.frame)})
	}
}

// fillSetup completes the m30_setup context: the trigger, the entry zone, the stop and the targets with every candidate.
func (s *Strategy) fillSetup(v *view, ctx *opportunity.SwingContext, setupID string, p poi, t trigger, e entryZone, targets []Target, cands []candidate, validUntil int64) {
	ctx.SetupID = setupID
	zoneLow, zoneHigh := v.band(e.low, e.high)
	ctx.M30 = &opportunity.SwingM30{
		TouchTime: t.touchTime, Swept: t.swept, ChochLevel: v.out(t.chochLevel), ChochTime: t.chochTime, ChochBodyATR: t.chochBody,
		ProtectedLow: v.out(t.low), ProtectedTime: t.lowTime, ZoneLow: zoneLow, ZoneHigh: zoneHigh, ZoneWidened: e.widened,
	}
	if t.swept {
		ctx.M30.SweptLevel, ctx.M30.SweepSource = v.out(t.sweptLevel), string(t.sweepFrame)
	}
	ctx.Invalidation = v.out(e.invalidation)
	ctx.Stop = v.out(e.stop)
	ctx.StopPips = e.stopDistance / s.cfg.pip()
	ctx.ValidUntil = validUntil
	ctx.Targets = make([]opportunity.SwingTarget, len(targets))
	for i, tg := range targets {
		ctx.Targets[i] = opportunity.SwingTarget{Price: v.out(tg.Price), R: tg.R, Label: tg.Label, Source: tg.Source, Frame: tg.Frame}
	}
	ctx.Candidates = make([]opportunity.SwingTargetCandidate, len(cands))
	for i, c := range cands {
		ctx.Candidates[i] = opportunity.SwingTargetCandidate{Price: v.out(c.target), R: c.r, Label: c.label, Source: c.source, Frame: string(c.frame), Kept: c.kept, Reason: c.reason}
	}
}

// candidate is the executable opportunity of one M5 confirmation.
func (s *Strategy) candidate(v *view, d1 d1Read, p poi, t trigger, e entryZone, targets []Target, cands []candidate, c confirmation, attempt int, validUntil int64, atrs opportunity.SwingATR, poiID, setupID string) (opportunity.Candidate, string) {
	side := sideName(v.buy)
	anchor := p.zone.Swing.Time
	structuralID := fmt.Sprintf("technique:htf_swing:%s:%d:%d", side, anchor, t.chochTime)
	setupKey := fmt.Sprintf("htf_swing:%s:%d:%d:%d", side, anchor, t.chochTime, attempt)
	score := s.score(d1, p, t, c, targets)
	ctx := s.baseContext(v, opportunity.SwingStageExecutable, poiID, d1, p, atrs)
	s.fillSetup(v, &ctx, setupID, p, t, e, targets, cands, validUntil)
	ctx.M5 = &opportunity.SwingM5{TouchTime: c.touchTime, Confirmation: c.kind, ConfirmationTime: c.time, Level: v.out(c.level)}
	if c.hasRefined {
		lo, hi := v.band(c.refinedLow, c.refinedHigh)
		ctx.M5.RefinedEntry = &opportunity.SwingBand{Low: lo, High: hi}
	}
	evidence := []string{
		"htf_swing_d1_bias", "htf_swing_h4_poi", "htf_swing_m30_choch", "htf_swing_m5_" + c.kind,
	}
	if t.swept {
		evidence = append(evidence, "htf_swing_m30_sweep")
	}
	if e.widened {
		evidence = append(evidence, "htf_swing_entry_zone_widened")
	}
	if c.hasRefined {
		evidence = append(evidence, "htf_swing_m5_refined_entry")
	}
	targetsOut := make([]opportunity.Target, len(targets))
	for i, tg := range targets {
		targetsOut[i] = opportunity.Target{Price: market.PriceLevel{Price: market.Price(v.out(tg.Price)), Label: tg.Label}}
	}
	id, err := opportunity.DeterministicID(opportunity.Identity{
		Strategy: opportunity.StrategyID(ID), StrategyVersion: Version, Symbol: s.symbol(v), Direction: dirOf(v.buy), SetupKey: setupKey,
	})
	if err != nil {
		return opportunity.Candidate{}, ReasonInvalidStopGeometry
	}
	lo, hi := v.band(e.low, e.high)
	pLow, pHigh := v.band(p.zone.Low, p.zone.High)
	expiresAt := validUntil
	candidate := opportunity.Candidate{
		ID: id, Strategy: opportunity.StrategyID(ID), StrategyVersion: Version, Symbol: s.symbol(v), Direction: dirOf(v.buy),
		StructuralID: structuralID, StructureTimeframe: market.H4,
		Structure: &opportunity.StructureZone{Timeframe: market.H4, Low: pLow, High: pHigh, FormedAt: p.zone.ConfirmedAt},
		Entry:     opportunity.EntryZone{Low: lo, High: hi},
		// The published stop. The thesis invalidation (above it, by the buffer) is Swing.Invalidation.
		Invalidation: market.PriceLevel{Price: market.Price(v.out(e.stop)), Label: "htf_swing_technical_stop"},
		Targets:      targetsOut,
		Quality:      opportunity.StrategyQuality{Overall: score.Overall, Components: score.Components},
		FormedAt:     t.chochTime, CreatedAt: c.time, ExpiresAt: expiresAt,
		Provenance: opportunity.AnalysisProvenance{
			StructureVersion: "v2", LiquidityVersion: "v1", ZoneVersion: "v1", ConfigVersion: 3, ConfigFingerprint: s.fingerprint,
		},
		Reaction: &opportunity.ReactionConfirmation{
			ZoneID: structuralID, TouchBarTime: c.touchTime, ConfirmationBarTime: c.time, ReactionType: "rejection", Pattern: c.kind,
		},
		Swing: &ctx,
	}
	for _, code := range evidence {
		candidate.Evidence = append(candidate.Evidence, opportunity.Evidence{Code: code})
	}
	if err := candidate.Validate(); err != nil {
		return opportunity.Candidate{}, ReasonInvalidStopGeometry
	}
	return candidate, ""
}

func (s *Strategy) symbol(v *view) market.Symbol { return v.ctx.Symbol }
