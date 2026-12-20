package demand

// Tap publishing (PR-SD1, publish_on: tap). The zone is published on the closed M5 bar that FIRST returns to its proximal (upper) edge. No reaction is judged here: the
// Algo Bot waits for a lower-timeframe change of character out of the zone. A zone publishes only when every condition holds: its departure broke structure, this
// is its first return, the higher frame agrees (location, then trend or nesting), an M5 zone has a higher-frame parent, and there is room.

import (
	"math"
	"strings"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/techniquezone"
)

const (
	publishOnConfirmation = "confirmation"
	publishOnTap          = "tap"

	refusedNotFresh         = "zone_not_fresh"
	refusedNoDepartureBreak = "departure_no_break"
	refusedWrongHalf        = "zone_wrong_half"
	refusedAgainstHTF       = "against_htf"
	refusedM5Unnested       = "m5_zone_unnested"

	tapEvidence       = "m5_demand_zone_tap"
	htfNestedEvidence = "htf_context_nested"

	// derivedATRBars and derivedFractalBars are the ATR length and fractal width of a context frame built here from H1 (the frames the engine builds use the same).
	derivedATRBars     = 14
	derivedFractalBars = 2
)

// tapContext is what the context frames say, read once per evaluation and only when a zone is being tapped.
type tapContext struct {
	ctx    *analysiscontext.MarketContext
	exec   []market.Candle
	frames map[market.Timeframe]*analysiscontext.LegacyFrame
	zones  map[market.Timeframe][]contextZone
}

// contextZone is this strategy's own zone on a context or parent frame.
type contextZone struct {
	low, high  float64
	breakIndex int // the last candle of its departure on its frame
}

func newTapContext(ctx *analysiscontext.MarketContext, exec []market.Candle) *tapContext {
	return &tapContext{ctx: ctx, exec: exec, frames: map[market.Timeframe]*analysiscontext.LegacyFrame{}, zones: map[market.Timeframe][]contextZone{}}
}

// contextTimeframe is the frame a zone of tf takes its direction and location from: H1 for an M5 or M15 zone, H4 for an H1 zone.
func contextTimeframe(tf market.Timeframe) market.Timeframe {
	if tf == market.H1 {
		return market.H4
	}
	return market.H1
}

// frame is the context's frame of tf. H4 is built from the H1 bars when the feed delivers none (FX).
func (t *tapContext) frame(tf market.Timeframe) *analysiscontext.LegacyFrame {
	if found, ok := t.frames[tf]; ok {
		return found
	}
	var out *analysiscontext.LegacyFrame
	if f := t.ctx.Timeframes[tf]; f != nil && f.Legacy != nil && len(f.Legacy.Bars) >= 10 {
		out = f.Legacy
	} else if tf == market.H4 {
		if h1 := t.ctx.Timeframes[market.H1]; h1 != nil && h1.Legacy != nil {
			out = frameFromBars(aggregateH4(h1.Legacy.Bars))
		}
	}
	t.frames[tf] = out
	return out
}

// aggregateH4 folds H1 bars into UTC-aligned H4 bars. A bucket the market closed inside keeps the bars it had; the last bucket is kept only once it has closed.
func aggregateH4(h1 []market.Candle) []market.Candle {
	const bucket, hour = int64(4 * 3600), int64(3600)
	var out []market.Candle
	for i := 0; i < len(h1); {
		start := h1[i].Time - h1[i].Time%bucket
		candle := market.Candle{Time: start, Open: h1[i].Open, High: h1[i].High, Low: h1[i].Low}
		j := i
		for ; j < len(h1) && h1[j].Time-h1[j].Time%bucket == start; j++ {
			candle.High, candle.Low, candle.Close = math.Max(candle.High, h1[j].High), math.Min(candle.Low, h1[j].Low), h1[j].Close
			candle.Volume += h1[j].Volume
		}
		if j < len(h1) || h1[j-1].Time+hour >= start+bucket {
			out = append(out, candle)
		}
		i = j
	}
	return out
}

// frameFromBars is the part of a legacy frame the zone and context reads need.
func frameFromBars(bars []market.Candle) *analysiscontext.LegacyFrame {
	if len(bars) < 10 {
		return nil
	}
	atr := techniquezone.ATRSeries(bars, derivedATRBars)
	swings := techniquezone.FindSwings(bars, derivedFractalBars, 0, swingZigzagATR, atr, -1)
	return &analysiscontext.LegacyFrame{Bars: bars, ATR: atr, Swings: swings, Structure: techniquezone.MarketStructure(swings)}
}

// liveZones are this strategy's zones on tf that are still zones: not closed through, a zone and not a region, strong enough and not aged.
func (s *Strategy) liveZones(t *tapContext, tf market.Timeframe) []contextZone {
	if found, ok := t.zones[tf]; ok {
		return found
	}
	var out []contextZone
	if frame := t.frame(tf); frame != nil {
		atr := medianATR(frame.ATR)
		for _, z := range s.detectZones(frame.Bars, frame.ATR, tf) {
			if state := breachOf(z.Low, frame.Bars, z.Origin, atr, s.cfg.PipSize); state.Terminal || state.Pending {
				continue
			}
			if f := z.Formation; f != nil {
				if f.TooWide || f.TooNarrow || f.Aged || f.Strength < s.cfg.Formation.MinimumStrength {
					continue
				}
			} else if atr > 0 && z.High-z.Low > s.cfg.MaximumZoneATR*atr {
				continue
			}
			out = append(out, contextZone{low: z.Low, high: z.High, breakIndex: z.BreakIndex})
		}
	}
	t.zones[tf] = out
	return out
}

// freshAtApproach reports a zone that had not been returned to before the approach the decision bar belongs to. The approach is the run of latest execution bars that
// trade at or through the zone's proximal edge: price reaching a zone nested inside has necessarily entered this one first.
func (t *tapContext) freshAtApproach(z contextZone, tf market.Timeframe) bool {
	frame := t.frame(tf)
	minutes, ok := tf.Minutes()
	if frame == nil || !ok || z.breakIndex < 0 || z.breakIndex >= len(frame.Bars) || len(t.exec) == 0 {
		return false
	}
	start := len(t.exec)
	for start > 0 && t.exec[start-1].Low <= z.high {
		start--
	}
	approach := t.exec[len(t.exec)-1].Time
	if start < len(t.exec) {
		approach = t.exec[start].Time
	}
	span := int64(minutes) * 60
	formed := frame.Bars[z.breakIndex].Time + span
	for _, b := range t.exec[:start] {
		if b.Time >= formed && b.Low <= z.high {
			return false
		}
	}
	for _, b := range frame.Bars[z.breakIndex+1:] {
		if b.Time+span <= approach && b.Low <= z.high && b.High >= z.low {
			return false
		}
	}
	return true
}

// nestedIn reports a fresh zone of this strategy on tf that holds the whole of [low, high].
func (s *Strategy) nestedIn(t *tapContext, tf market.Timeframe, low, high float64) bool {
	for _, z := range s.liveZones(t, tf) {
		if low >= z.low-s.cfg.PipSize && high <= z.high+s.cfg.PipSize && t.freshAtApproach(z, tf) {
			return true
		}
	}
	return false
}

// departureBreak is the event the departure made: a close, within the leg out of the base, above the last swing high before it on the zone's frame (BOS or CHoCH).
// EventNone when it made none.
func (s *Strategy) departureBreak(in instance) structure.EventKind {
	if in.Frame == nil || in.FrameConfirmed < 0 || in.FrameConfirmed >= len(in.Frame.Bars) || in.LegStart <= 0 || in.LegStart > in.FrameConfirmed {
		return structure.EventNone
	}
	bars := in.Frame.Bars[:in.FrameConfirmed+1]
	atr := in.Frame.ATR
	if len(atr) > len(bars) {
		atr = atr[:len(bars)]
	}
	var before []structure.Swing
	for _, sw := range techniquezone.FindSwings(bars, s.cfg.StructurePivotBars, 0, swingZigzagATR, atr, -1) {
		if sw.Index >= in.LegStart {
			continue
		}
		kind := structure.SwingHigh
		if sw.Kind == "low" {
			kind = structure.SwingLow
		}
		excursion := atrAt(atr, sw.Index, 1)
		before = append(before, structure.Swing{ID: zoneID(in.Timeframe, bars[sw.Index].Time), Kind: kind, Layer: structure.StructureInternal, Price: market.Price(sw.Price), Time: bars[sw.Index].Time, ExcursionPrice: excursion, ExcursionATR: 1})
	}
	layer := structure.BuildLayerState(structure.StructureInternal, before, epsilonATRFraction)
	if layer.LastHigh == nil {
		return structure.EventNone
	}
	for i := in.LegStart; i < len(bars); i++ {
		if bars[i].Close > float64(layer.LastHigh.Price) {
			return structure.ClassifyEvent(structure.StructureBreak{Type: structure.BreakClose, Direction: market.Buy, BrokenSwingID: layer.LastHigh.ID}, layer)
		}
	}
	return structure.EventNone
}

// returnsBefore counts the returns to the proximal edge before the decision bar, from the execution bars the zone could first be touched on.
func returnsBefore(exec []market.Candle, from int, proximal float64) int {
	count, inside := 0, false
	for i := maxInt(from, 0); i < len(exec)-1; i++ {
		touched := exec[i].Low <= proximal
		if touched && !inside {
			count++
		}
		inside = touched
	}
	return count
}

// riskPrice is the stop distance the Algo Bot will give the entry, the unit the room is measured in: the instrument's widest stop where structure is held to one (FX),
// else room_risk_pips (XAU's fixed stop). 0 when neither is configured.
func (s *Strategy) riskPrice() float64 {
	pip := s.cfg.StopBudget.PipSize
	if !(pip > 0) {
		pip = s.cfg.PipSize
	}
	if s.cfg.StopBudget.MaxPips > 0 {
		return s.cfg.StopBudget.MaxPips * pip
	}
	return s.cfg.RoomRiskPips * pip
}

// tap decides one zone on the decision bar. A zone the bar does not reach is silent; refuse is told why a tapped zone did not publish.
func (s *Strategy) tap(v *view, t *tapContext, in instance, refuse func(reason string)) *decision {
	bars := v.frame.Bars
	last := len(bars) - 1
	structLow, structHigh := in.structural()
	invalidation := structLow - s.cfg.InvalidationBufferATR*v.atr // S
	if in.TouchableFrom > last || bars[last].Low > structHigh || v.price < invalidation {
		return nil // not tapped, or the bar closed beyond the stop: nothing to publish
	}
	if in.Mitigated && in.Touches > retestMaxTouches {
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
	if maxInt(in.Touches, returnsBefore(bars, in.TouchableFrom, structHigh)) > s.cfg.MaximumZoneTouches {
		refuse(refusedNotFresh)
		return nil
	}
	event := structure.EventNone
	if s.cfg.RequireDepartureBreak {
		if event = s.departureBreak(in); event == structure.EventNone {
			refuse(refusedNoDepartureBreak)
			return nil
		}
	}
	tf := in.Timeframe
	if tf == "" {
		tf = market.M5
	}
	if tf == market.M5 && s.cfg.M5RequiresParent && !s.nestedIn(t, market.M15, structLow, structHigh) && !s.nestedIn(t, market.H1, structLow, structHigh) {
		refuse(refusedM5Unnested)
		return nil
	}
	contextTF := contextTimeframe(tf)
	frame := t.frame(contextTF)
	if s.cfg.RequireHTFLocation {
		position := math.NaN()
		if frame != nil {
			position = dealingRange(frame.Bars, frame.ATR, contextTF, bars, s.cfg.StructurePivotBars).position(structHigh)
		}
		if !(position <= 0.5) { // an unreadable range is not a discount
			refuse(refusedWrongHalf)
			return nil
		}
		in.PDPosition = position
	}
	nested := false
	if s.cfg.RequireHTFTrendOrNesting {
		nested = s.nestedIn(t, contextTF, structLow, structHigh)
		if !nested && (frame == nil || frame.Structure != "up") {
			refuse(refusedAgainstHTF)
			return nil
		}
	}
	z := in.band()
	factors := v.factorsFor(z, "")
	if v.fibTouch(structHigh) {
		factors.FibTouch = true
	}
	score := confluence.Evaluate(confluence.ZoneQuality{Score: z.Score, Touches: z.Touches}, factors, s.cfg.Confluence, 0)
	if score.SelectedStars < s.cfg.ConfluenceFloor {
		return nil
	}
	// Room is judged from one stop distance above S. The Algo Bot's entry (SD1b) can be anywhere the CHoCH closes, so this is an assumed fill, not its worst one.
	risk := s.riskPrice()
	if !(risk > 0) {
		risk = structHigh - invalidation
	}
	reference := invalidation + risk
	room := roomResult{Target: reference + s.cfg.FallbackTargetR*risk, Label: fixedRewardRisk}
	if list := v.obstacles(in, structHigh); len(list) > 0 {
		room.Target, room.Label = list[0], "nearest_opposing_structure"
	}
	target, ok := v.limitTarget()(reference, room.Target)
	if !ok || target-reference < s.cfg.MinimumTargetR*risk-tolerance {
		refuse(refusedNoTargetRoom)
		return nil
	}
	room.Target, room.RoomR = target, (target-reference)/risk
	at := bars[last].Time
	return &decision{
		inst: in, v: v, id: v.instanceID(in),
		conf: &confirmation{TouchIndex: last, ConfirmationIndex: last, TouchTime: at, ConfirmationTime: at},
		res:  &result{zone: z, structuralLow: structLow, structuralHigh: structHigh, score: score, stars: score.SelectedStars},
		// The published band is the whole zone: the Algo Bot takes its entry from the lower timeframe, not from a price Go chooses inside it.
		reference: structHigh, entryLow: structLow, entryHigh: structHigh, invalidation: invalidation, room: room,
		tap: true, departure: strings.ToLower(event.String()), nested: nested,
	}
}

// bestTap is the single best tapped zone of the decision bar.
func (s *Strategy) bestTap(base *view, instances []instance, refuse func(in instance, reason string)) *decision {
	t := newTapContext(base.market, base.frame.Bars)
	var found []*decision
	for _, in := range instances {
		in := in
		if d := s.tap(base, t, in, func(reason string) { refuse(in, reason) }); d != nil {
			found = append(found, d)
		}
	}
	return s.choose(found, refuse)
}
