package supply

import (
	"fmt"
	"math"
	"strings"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/fib"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/techniquezone"
)

// tolerance is the comparison slack of the entry and level tests.
const tolerance = 1e-9

// view is the execution frame as one evaluation reads it: the closed M5 bars and the frame's read-only facts (its ATR, grabs, swings, pools, the higher
// timeframe bias). It decides nothing.
type view struct {
	market *analysiscontext.MarketContext // the closed-bar context the canonical opposing barrier book is read from
	frame  *analysiscontext.LegacyFrame
	read   analysiscontext.LegacyRead
	cfg    *Config
	price  float64 // the latest closed bar's close
	atr    float64 // the execution frame's detector ATR (1 when the frame has none: a placeholder for admission arithmetic that quality must never read as a measurement)
	// atrKnown is false when the execution frame has no detector ATR.
	atrKnown bool
}

func newView(ctx *analysiscontext.MarketContext, cfg *Config) (*view, bool) {
	if ctx == nil || ctx.Legacy == nil {
		return nil, false
	}
	frame := ctx.Timeframes[market.M5]
	if frame == nil || frame.Legacy == nil || len(frame.Legacy.Bars) < 5 {
		return nil, false
	}
	bars := frame.Legacy.Bars
	atr := frame.Legacy.DetectorATR
	known := atr > 0
	if !known {
		atr = 1
	}
	return &view{market: ctx, frame: frame.Legacy, read: *ctx.Legacy, cfg: cfg, price: bars[len(bars)-1].Close, atr: atr, atrKnown: known}, true
}

func (v *view) htfAligned() bool { return v.read.AlignedWithHTF(market.Sell) }

// entryValid: price is at the band or within maximum_entry_atr of its proximal (lower) edge, and not above it.
func (v *view) entryValid(z zoneBand) bool {
	if v.price > z.High()+tolerance {
		return false
	}
	distance := 0.0
	if !(z.Low() <= v.price && v.price <= z.High()) {
		distance = z.Low() - v.price
	}
	return distance <= math.Max(0, v.atr)*math.Max(0, v.cfg.MaximumEntryATR)+tolerance
}

func (v *view) levelValid(level float64) bool { return level >= v.price-tolerance }

func (v *view) zoneDistance(z zoneBand) float64 {
	if z.Low() <= v.price && v.price <= z.High() {
		return 0
	}
	return math.Abs(z.Low() - v.price)
}

// zoneKey is the band's reference level: the proximal edge once price is below it, the far one otherwise.
func (v *view) zoneKey(z zoneBand) float64 {
	if z.Low() >= v.price-tolerance {
		return z.Low()
	}
	return z.High()
}

// zoneGrab is the latest bearish liquidity grab whose buy-side pool lies in or just above the band.
func (v *view) zoneGrab(z zoneBand) *techniquezone.Grab {
	for i := len(v.frame.Grabs) - 1; i >= 0; i-- {
		grab := v.frame.Grabs[i]
		if grab.Direction != "bear" || grab.Pool.Side != "buy" {
			continue
		}
		width := math.Max(z.High()-z.Low(), 0)
		tol := math.Max(grab.Pool.Band, math.Max(width, v.cfg.PipSize))
		if z.Low() <= grab.Pool.Level && grab.Pool.Level <= z.High()+tol {
			return &grab
		}
	}
	return nil
}

// recentCHoCH: a downward change of character within the last lookback bars.
func (v *view) recentCHoCH(lookback int) bool {
	earliest := maxInt(0, len(v.frame.Bars)-maxInt(1, lookback)-1)
	for _, brk := range v.frame.Breaks {
		if brk.Kind == "CHoCH" && brk.Direction == "down" && brk.Index >= earliest {
			return true
		}
	}
	return false
}

// reactionFrom looks for a confirmed reaction off the band on the execution bars; no bar before minIndex (the first bar that can touch the zone) counts.
func (v *view) reactionFrom(low, high float64, grab *techniquezone.Grab, minIndex int) *confirmation {
	lookback := maxInt(1, v.cfg.ReactionLookbackBars)
	params := confirmParams{
		MinIndex: minIndex, Direction: string(market.Sell), Low: low, High: high, TouchLookback: lookback, ConfirmLookback: lookback,
		HasCHoCH: v.recentCHoCH(lookback), AllowUnconfirmed: v.cfg.CandleConfirmationOptional, ATR: v.atr, EngulfingMinimumRangeATR: v.cfg.EngulfingMinimumRangeATR,
	}
	if grab != nil {
		params.Grabs = []grabRef{{Index: grab.Index, Grade: grab.Grade}}
	}
	return evaluateConfirmation(v.frame.Bars, params)
}

func (v *view) fibTouch(level float64) bool {
	if !v.cfg.FibonacciEnabled || v.atr <= 0 {
		return false
	}
	ladder := v.frame.FibLadder
	if len(ladder) == 0 {
		swings := make([]structure.Swing, 0, len(v.frame.Swings))
		for _, swing := range v.frame.Swings {
			kind := structure.SwingHigh
			if swing.Kind == "low" {
				kind = structure.SwingLow
			}
			swings = append(swings, structure.Swing{Kind: kind, Price: market.Price(swing.Price)})
		}
		ladder = fib.LadderForPrice(swings, level)
	}
	_, ok := fib.NearestLevel(ladder, market.Price(level), market.Price(v.atr), v.cfg.FibonacciEpsilonATR)
	return ok
}

// result is a decision that passed the qualification.
type result struct {
	zone           zoneBand // the entry band
	structuralLow  float64
	structuralHigh float64
	score          confluence.Score
	stars          int
}

// finish is the qualification: level and entry validity, the fibonacci touch, the confluence stars and the confluence floor. The entry band was clipped to
// its proximal slice when the instance was built.
func (v *view) finish(level float64, z zoneBand, factors confluence.Factors, structLow, structHigh float64) *result {
	outLow, outHigh := structLow, structHigh
	if !v.levelValid(level) || !v.entryValid(z) {
		return nil
	}
	if v.fibTouch(level) {
		factors.FibTouch = true
	}
	score := confluence.Evaluate(confluence.ZoneQuality{Score: z.Score, Touches: z.Touches}, factors, v.cfg.Confluence, 0)
	if score.SelectedStars < v.cfg.ConfluenceFloor {
		return nil
	}
	return &result{zone: z, structuralLow: outLow, structuralHigh: outHigh, score: score, stars: score.SelectedStars}
}

func (r *result) confluenceContext() *opportunity.ConfluenceContext {
	score := r.score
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

// decision is one zone's confirmed reaction on the bar, with the geometry it was judged on.
type decision struct {
	inst         instance
	v            *view
	conf         *confirmation
	res          *result
	id           string
	reference    float64 // the proximal edge of the entry band (the fitted band's)
	entryLow     float64 // the published entry band: the zone, or the part of it from which the stop is within the instrument cap (stop_budget_deep_entry)
	entryHigh    float64
	invalidation float64
	anchored     bool   // the reaction's own extreme set the stop
	budgetCode   string // stop-budget evidence ("" without a budget)
	room         roomResult
	plan         strategyutil.EntryPlan       // the entry candidates evaluated and the one chosen (swing model); empty under the legacy model
	selection    *strategyutil.SelectionFacts // the setup-selection factors, read when a rule is configured (nil otherwise)
}

func (in instance) band() zoneBand {
	return zoneBand{Bottom: in.Low, Top: in.High, Side: "supply", Score: in.Score, Touches: in.Touches}
}

// factorsFor are the confluence factors the confirmation actually showed.
func (v *view) factorsFor(z zoneBand, kind string) confluence.Factors {
	factors := confluence.Factors{
		HTFAligned: v.htfAligned(), Touches: z.Touches,
		WickRejection:       kind == patternWickRejection,
		DisplacementGrade:   kind == patternEngulfing,
		StructuralAgreement: kind == patternSweepReclaim || kind == patternStrongReclaim,
	}
	if kind == patternRejectionCHoCH {
		factors.WickRejection, factors.CHoCH = true, true
	}
	return factors
}

// publish decides one zone: publishCandidate, then the setup-selection rule (PR-SEL2), applied last so that it refuses only what would otherwise publish. refuse is
// told why a zone that was in play did not publish.
func (s *Strategy) publish(base *view, in instance, refuse func(reason string)) *decision {
	return s.applySelection(base, in, s.publishCandidate(base, in, refuse), refuse)
}

// applySelection is the setup-selection rule of PR-SEL2, applied to a decision that would otherwise publish: it reads the factors on closed bars, publishes them
// as evidence and refuses the setup the configured rule names (nil when refused). Nothing configured: the decision is returned untouched.
func (s *Strategy) applySelection(base *view, in instance, d *decision, refuse func(reason string)) *decision {
	if d == nil || !s.cfg.Selection.Enabled() {
		return d
	}
	facts := strategyutil.ComputeFacts(strategyutil.FactsInput{
		Market: base.market, Direction: market.Sell, ExecutionBars: base.frame.Bars, EntryLow: d.entryLow, EntryHigh: d.entryHigh,
		StructureBars: in.structureBars(), StructureTimeframe: in.Timeframe, StructureATR: in.structureATR(), Formed: in.OriginTime, FormedKnown: in.OriginTime > 0 && in.OriginTime < d.conf.TouchTime, Touch: d.conf.TouchTime,
	})
	d.selection = &facts
	if reason := s.cfg.Selection.Reason(market.Sell, facts); reason != "" {
		refuse(reason)
		return nil
	}
	return d
}

// structureBars are the closed bars of the frame the zone was found on (the execution bars when it has no frame of its own).
func (in instance) structureBars() []market.Candle {
	if in.Frame == nil {
		return nil
	}
	return in.Frame.Bars
}

// structureATR is the ATR of the frame the zone was found on: the detectors' Wilder ATR, else the one measured when the zone was built.
func (in instance) structureATR() float64 {
	if in.Frame != nil && in.Frame.DetectorATR > 0 {
		return in.Frame.DetectorATR
	}
	return in.FrameATR
}

// publishCandidate decides one zone: entry validity, the reaction after the zone formed, the qualification, the stop and the stop budget, then room.
func (s *Strategy) publishCandidate(base *view, in instance, refuse func(reason string)) *decision {
	if in.Mitigated && in.Touches > retestMaxTouches {
		return nil
	}
	if s.cfg.MaximumZoneTouches > 0 && in.Touches > s.cfg.MaximumZoneTouches {
		return nil // a zone touched this often is spent
	}
	v := base
	z := in.band()
	structLow, structHigh := in.structural()
	if !v.entryValid(z) {
		return nil
	}
	if in.weak(s.cfg.Formation) {
		refuse(refusedZoneStrength)
		return nil
	}
	if in.aged() {
		refuse(refusedZoneAged)
		return nil
	}
	conf := v.reactionFrom(structLow, structHigh, v.zoneGrab(z), in.TouchableFrom)
	if conf == nil {
		return nil
	}
	res := v.finish(v.zoneKey(z), z, v.factorsFor(z, conf.Type), structLow, structHigh)
	if res == nil {
		return nil
	}
	buffer := s.cfg.InvalidationBufferATR * v.atr
	invalidation, anchored := reactionAnchoredInvalidation(v.frame.Bars, conf, res.structuralHigh, buffer)
	if s.cfg.Formation.Swing() && s.cfg.Formation.EntryCandidates {
		return s.planned(v, in, conf, res, invalidation, anchored, structLow, structHigh, refuse)
	}
	// The stop stays where structure puts it; a band whose proximal edge risks more than the cap is cut to the part within it (a deeper entry).
	entryLow, entryHigh, budgetCode, ok := s.cfg.StopBudget.Fit(market.Sell, res.zone.Low(), res.zone.High(), invalidation)
	if !ok {
		return nil
	}
	reference := entryLow
	room := v.room(in, reference, math.Abs(reference-invalidation))
	if room.Refused {
		refuse(refusedNoTargetRoom)
		return nil
	}
	return &decision{
		inst: in, v: v, conf: conf, res: res, id: v.instanceID(in),
		reference: reference, entryLow: entryLow, entryHigh: entryHigh, invalidation: invalidation, anchored: anchored, budgetCode: budgetCode, room: room,
	}
}

// instanceID is the structure's stable identity: technique, side (always sell), the open time of the supply zone's own candle on the execution frame, and the
// higher timeframe when the zone lives there.
func (v *view) instanceID(in instance) string { return zoneID(in.Timeframe, in.OriginTime) }

// zoneID is that identity from its two facts: the zone's frame and the structure bar's own time, never an index (identity must not change when the origin
// leaves the M5 window).
func zoneID(timeframe market.Timeframe, origin int64) string {
	if timeframe != "" {
		return fmt.Sprintf("technique:supply_demand:sell:%d@%s", origin, timeframe)
	}
	return fmt.Sprintf("technique:supply_demand:sell:%d", origin)
}

// nestedDecisions marks the qualifying decisions whose structural zone lies inside this strategy's own qualifying zone on a longer frame (the duplicate-thesis rule).
func nestedDecisions(found []*decision, pip float64) []bool {
	refs := make([]strategyutil.ZoneRef, len(found))
	for i, d := range found {
		low, high := d.inst.structural()
		refs[i] = strategyutil.ZoneRef{Timeframe: d.inst.Timeframe, Low: low, High: high}
	}
	return strategyutil.NestedInHigherFrame(refs, pip, market.M5)
}

// best is the single best confirmed reaction among instances: highest stars, nearest entry on a tie.
func (s *Strategy) best(base *view, instances []instance, refuse func(in instance, reason string)) *decision {
	var found []*decision
	for _, in := range instances {
		in := in
		if d := s.publish(base, in, func(reason string) { refuse(in, reason) }); d != nil {
			found = append(found, d)
		}
	}
	// One candidate per thesis (S1): a zone nested inside this strategy's own qualifying zone on a longer frame is the same structure at a smaller scale; the higher
	// frame publishes and the nested one is counted duplicate_thesis (strategyutil.NestedInHigherFrame, the order of PreferHigherTimeframe). Only an M5 zone is
	// ever the nested one: M15 and H1 zones keep the previous version's behaviour, which is what makes the rollback exact.
	nested := nestedDecisions(found, s.cfg.PipSize)
	var best *decision
	bestDistance := math.Inf(1)
	for i, d := range found {
		if nested[i] {
			refuse(d.inst, refusedDuplicateThesis)
			continue
		}
		distance := d.v.zoneDistance(d.res.zone)
		if best == nil || d.res.stars > best.res.stars || d.res.stars == best.res.stars && distance < bestDistance {
			best, bestDistance = d, distance
		}
	}
	return best
}

func lowerTimeframe(tf market.Timeframe) string { return strings.ToLower(string(tf)) }

// planned decides the entry of a swing-anchored zone (SD-5): the planner evaluates the candidate prices inside the whole structural zone against the true invalidation
// (never moved), the effective risk, the stop cap, the room to the nearest opposing structure and the minimum entry width, and the shallowest feasible one is the
// entry. When none is feasible the setup is refused: the stop is not tightened, the zone is not stretched and the band is not widened.
func (s *Strategy) planned(v *view, in instance, conf *confirmation, res *result, invalidation float64, anchored bool, structLow, structHigh float64, refuse func(reason string)) *decision {
	budget := s.cfg.StopBudget
	tick := budget.PipSize / 10
	if !(tick > 0) {
		tick = s.cfg.PipSize / 10
	}
	plan := strategyutil.PlanEntry(strategyutil.EntrySpec{
		Sell: true, StructLow: structLow, StructHigh: structHigh, BodyEdge: in.Formation.BodyLow, Invalidation: invalidation,
		MaxBandWidth: widthCapOrUnbounded(in.EntryWidthCap), MinBandWidth: s.cfg.EntryMinimumWidthPrice, MaxDepthFraction: s.cfg.Formation.EntryMaxDepthFraction, Budget: budget,
		MinimumTargetR: s.cfg.MinimumTargetR, FallbackTargetR: s.cfg.FallbackTargetR, Tick: tick,
		Obstacles: func(reference float64) []float64 { return v.obstacles(in, reference) }, LimitTarget: v.limitTarget(),
	})
	chosen, ok := plan.Chosen()
	if !ok {
		switch plan.Refusal {
		case strategyutil.EntryRejectedNoRoom:
			refuse(refusedNoTargetRoom)
		case strategyutil.EntryRejectedStopCap:
			budget.Apply(structLow, invalidation) // counted as a stop-budget refusal, as before
			refuse(refusedStopBeyondCap)
		default:
			refuse(refusedNoFeasibleEntry)
		}
		return nil
	}
	code, _ := budget.Apply(chosen.Price, invalidation)
	if chosen.Kind == strategyutil.EntryStopCapFit {
		code = strategyutil.StopBudgetDeepEntryEvidence // the entry went deeper to meet the cap and the stop never moved
	}
	return &decision{
		inst: in, v: v, conf: conf, res: res, id: v.instanceID(in),
		reference: chosen.Price, entryLow: chosen.BandLow, entryHigh: chosen.BandHigh, invalidation: invalidation, anchored: anchored, budgetCode: code,
		room: roomResult{Target: chosen.Target, Label: chosen.TargetLabel, RoomR: chosen.RoomR}, plan: plan,
	}
}

// limitTarget limits a target by the canonical opposing barrier ahead of the entry (the book the Algo Bot's target-room check and the quality room read), so a target is
// never published beyond a blocking opposing zone. With no market context or no barrier policy there is no book and the target stands.
func (v *view) limitTarget() func(entry, target float64) (float64, bool) {
	return func(entry, target float64) (float64, bool) {
		if v.market == nil {
			return target, true
		}
		pip := v.cfg.StopBudget.PipSize
		if !(pip > 0) {
			pip = v.cfg.PipSize
		}
		room := strategyutil.MeasureScalpRoom(v.market, market.Sell, entry, target, 0, v.cfg.Barrier.RoomParams(pip, strategyutil.ScalpRoomATR(v.market, v.atr)))
		if !(room.Pips > 0) {
			return target, false
		}
		if room.Limiter == strategyutil.ScalpRoomLimitedByBarrier {
			return entry - room.Pips*pip, true
		}
		return target, true
	}
}
