package htfswing

import (
	"math"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/liquidity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// biasEqualATR is the share of a D1 ATR two swings must differ by to count as higher or lower (a double top or bottom is neither).
const biasEqualATR = 0.05

// readD1 reads the daily bias (BUY orientation): the D1 structure is bullish (the highest definitive of the major and intermediate layers), the last D1 break
// was UP (a close through a confirmed swing high), and the last closed D1 bar closed above the protected low (the higher low that produced the break). The
// premium/discount position is context and a quality input, never a veto.
func (s *Strategy) readD1(v *view) (d1Read, string) {
	f := v.d1
	var r d1Read
	// The D1 layer state is read from the confirmed swings (internal or stronger) of the frame itself: higher highs AND higher lows over the last two of each. The
	// engine's per-layer trend (structure.BuildLayerState) classifies each layer apart, and a daily swing alternates between the layers: on four months of real XAU the
	// intermediate layer held one swing, so it was "range" through a clear downtrend.
	atr0, ok0 := f.atrLast()
	if !ok0 {
		return r, ReasonD1NoBias
	}
	highs, lows := f.swingsOf(structure.SwingHigh), f.swingsOf(structure.SwingLow)
	if len(highs) < 2 || len(lows) < 2 {
		return r, ReasonD1NoBias
	}
	eps := biasEqualATR * atr0
	hh := float64(highs[len(highs)-1].Price) > float64(highs[len(highs)-2].Price)+eps
	hl := float64(lows[len(lows)-1].Price) > float64(lows[len(lows)-2].Price)+eps
	layer := structure.StructureInternal
	if !hh || !hl {
		return r, ReasonD1NoBias
	}
	ups, downs := f.breaksUp(), f.breaksDown()
	if len(ups) == 0 {
		return r, ReasonD1NoBias
	}
	last := ups[len(ups)-1]
	if len(downs) > 0 && downs[len(downs)-1].index > last.index {
		return r, ReasonD1NoBias
	}
	// The protected low: the lowest confirmed swing low formed between the swing high the break went through and the break itself; failing one, the latest swing
	// low known by the break.
	var protectedPrice float64
	var protectedTime int64
	found := false
	for _, sw := range f.swingsOf(structure.SwingLow) {
		if sw.Time >= last.levelTime && sw.Time < last.time && sw.ConfirmedAt <= last.time {
			if !found || float64(sw.Price) < protectedPrice {
				protectedPrice, protectedTime, found = float64(sw.Price), sw.Time, true
			}
		}
	}
	if !found {
		for _, sw := range f.swingsOf(structure.SwingLow) {
			if sw.ConfirmedAt <= last.time && sw.Time >= protectedTime {
				protectedPrice, protectedTime, found = float64(sw.Price), sw.Time, true
			}
		}
	}
	lastBar := f.last()
	if !found || lastBar.Close <= protectedPrice {
		return r, ReasonD1NoBias
	}
	atr, ok := f.atrLast()
	if !ok {
		return r, ReasonD1NoBias
	}
	protectedIndex := f.firstAtOrAfter(protectedTime)
	high := f.highestHigh(protectedIndex, len(f.bars)-1)
	if !(high > protectedPrice) {
		return r, ReasonD1NoBias
	}
	pd := math.Max(0, math.Min(1, (lastBar.Close-protectedPrice)/(high-protectedPrice)))
	return d1Read{
		brk: last, protected: protectedPrice, protectedTime: protectedTime, rangeLow: protectedPrice, rangeHigh: high, pd: pd,
		atr: atr, lastClose: lastBar.Close, lastBarTime: lastBar.Time, layer: layer,
	}, ""
}

// findPOI is the H4 point of interest: the demand zone (swing-anchored, structure.FormSwingZonesDetailed) that originated the LAST up break of H4, that is the base of
// the leg that closed through the prior swing high. It is refused when an H4 bar closed beyond its distal edge, when it was traded into and left once already, or
// when it is further than max_poi_distance_d1_atr D1 ATRs from price.
func (s *Strategy) findPOI(v *view, d1 d1Read, nowClose int64) (poi, string) {
	f := v.h4
	var p poi
	ups := f.breaksUpAt(structure.StructureIntermediate)
	if len(ups) == 0 {
		return p, ReasonH4NoPOI
	}
	brk := ups[len(ups)-1]
	origin := f.lowestLow(f.firstAtOrAfter(brk.levelTime), brk.index-1)
	if origin < 0 || origin >= brk.index {
		return p, ReasonH4NoPOI
	}
	atr, ok := f.atrLast()
	if !ok {
		return p, ReasonH4NoPOI
	}
	zones, _ := structure.FormSwingZonesDetailed(false, f.bars, f.series(), []structure.Leg{{Start: origin, End: brk.index}}, s.cfg.Zone)
	var chosen *structure.SwingZone
	for i := range zones {
		z := &zones[i]
		if z.TooWide || z.TooNarrow {
			continue
		}
		if chosen == nil || z.ConfirmedIndex > chosen.ConfirmedIndex {
			chosen = z
		}
	}
	if chosen == nil || chosen.ConfirmedIndex >= len(f.bars) {
		return p, ReasonH4NoPOI
	}
	z := *chosen
	touch := int64(0)
	for i := z.ConfirmedIndex + 1; i < len(f.bars); i++ {
		if f.bars[i].Close < z.Low {
			return p, ReasonH4POIInvalidated
		}
		if touch == 0 && f.bars[i].Low <= z.High {
			touch = f.bars[i].Time
		}
	}
	// First touch only: the setup that follows a touch lives for the trigger window plus the entry validity; a zone first touched longer ago than that has been
	// traded into and left.
	chain := int64(s.cfg.TriggerWindowM30Bars)*1800 + int64(s.cfg.EntryValidHours*3600) + f.step
	if touch != 0 && nowClose-touch > chain {
		return p, ReasonH4POIMitigated
	}
	if touch == 0 {
		price := v.m5.last().Close
		if price-z.High > s.cfg.MaxPOIDistanceD1ATR*d1.atr {
			return p, ReasonH4POITooFar
		}
	}
	return poi{zone: z, brk: brk, originTime: f.bars[origin].Time, atr: atr, touchTime: touch}, ""
}

// armed reports whether price is close enough to the point of interest (or already in it) for the plan card to be posted.
func (s *Strategy) armed(v *view, p poi) bool {
	if p.touchTime != 0 {
		return true
	}
	return v.m5.last().Close-p.zone.High <= s.cfg.ArmDistanceH4ATR*p.atr
}

type triggerStatus int

const (
	triggerPending triggerStatus = iota // armed, no M30 CHoCH yet (and the window is still open)
	triggerFound
	triggerFailed
)

// findTrigger scans the M30 bars after the touch of the point of interest: the first bar that closes above the last confirmed M30 swing high formed before the
// post-touch low is the CHoCH. A close below the point of interest's distal edge before it kills the trigger (poi_failed); no CHoCH inside the window ends it
// (m30_trigger_window_expired).
func (s *Strategy) findTrigger(v *view, p poi) (trigger, triggerStatus, string) {
	m := v.m30
	var t trigger
	from := p.touchTime
	if from == 0 {
		// Untouched on the closed H4 bars: a touch can only be inside the H4 bar that is still forming.
		from = v.h4.closeTime(len(v.h4.bars) - 1)
	}
	touch := -1
	for i := m.firstAtOrAfter(from); i < len(m.bars); i++ {
		if m.bars[i].Low <= p.zone.High && m.bars[i].High >= p.zone.Low {
			touch = i
			break
		}
	}
	if touch < 0 {
		return t, triggerPending, ""
	}
	t.touchIndex, t.touchTime = touch, m.bars[touch].Time
	highs := m.swingsOf(structure.SwingHigh)
	last := minInt(len(m.bars)-1, touch+s.cfg.TriggerWindowM30Bars)
	for j := touch; j <= last; j++ {
		if m.bars[j].Close < p.zone.Low {
			return t, triggerFailed, ReasonPOIFailed
		}
		if j == touch {
			continue
		}
		low := m.lowestLow(touch, j-1)
		if low < 0 {
			continue
		}
		var level *structure.Swing
		for k := range highs {
			h := &highs[k]
			if h.Time < m.bars[low].Time && h.ConfirmedAt <= m.bars[j].Time && (level == nil || h.Time > level.Time) {
				level = h
			}
		}
		if level == nil || low >= j || !(m.bars[j].Close > float64(level.Price)) {
			continue
		}
		atr, ok := m.atrAt(j)
		if !ok {
			return t, triggerFailed, ReasonM30NoTrigger
		}
		t.lowIndex, t.lowTime, t.low = low, m.bars[low].Time, m.bars[low].Low
		t.chochIndex, t.chochTime, t.chochClose = j, m.bars[j].Time, m.closeTime(j)
		t.chochLevel, t.atr = float64(level.Price), atr
		t.chochBody = m.bars[j].Body() / atr
		t.legHigh = m.highestHigh(low, j)
		s.readSweep(v, &t)
		return t, triggerFound, ""
	}
	if len(m.bars)-1 >= touch+s.cfg.TriggerWindowM30Bars {
		return t, triggerFailed, ReasonM30NoTrigger
	}
	return t, triggerPending, ""
}

// readSweep records whether the post-touch low swept M30 or H4 liquidity: a confirmed swing low that was still unswept at the touch and that the leg from the touch
// to the post-touch low traded below (liquidity.DetectSweep on a pool built from the swing). Evidence and a quality input only.
func (s *Strategy) readSweep(v *view, t *trigger) {
	for _, f := range []*frame{v.m30, v.h4} {
		lowTime := t.lowTime
		var best *liquidity.Pool
		var bestFrame *frame
		for _, sw := range f.swingsOf(structure.SwingLow) {
			if sw.ConfirmedAt >= t.touchTime || sw.Time >= lowTime {
				continue
			}
			pool := liquidity.PoolFromSwing(sw, 0, 0)
			start := f.firstAtOrAfter(sw.ConfirmedAt)
			sweptAt, _, found := liquidity.DetectSweep(f.bars, start, pool)
			if !found || sweptAt < t.touchTime || sweptAt > lowTime {
				continue
			}
			if best == nil || float64(pool.Low) > float64(best.Low) {
				p := pool
				best, bestFrame = &p, f
			}
		}
		if best != nil {
			t.swept, t.sweptLevel, t.sweepFrame = true, float64(best.Low), bestFrame.tf
			return
		}
	}
}

// buildEntry is the M30 entry zone (the demand zone of the CHoCH leg, from the post-touch low to the CHoCH bar), its widening to the instrument minimum, the
// invalidation (the lower of the CHoCH leg's low and the point of interest's distal edge) and the technical stop below it.
func (s *Strategy) buildEntry(v *view, p poi, t trigger, d1 d1Read) (entryZone, string) {
	m := v.m30
	var e entryZone
	zones, _ := structure.FormSwingZonesDetailed(false, m.bars, m.series(), []structure.Leg{{Start: t.lowIndex, End: t.chochIndex}}, s.cfg.Zone)
	var chosen *structure.SwingZone
	for i := range zones {
		z := &zones[i]
		if z.TooWide || z.TooNarrow {
			continue
		}
		if chosen == nil || z.ConfirmedIndex > chosen.ConfirmedIndex {
			chosen = z
		}
	}
	if chosen == nil || chosen.ConfirmedIndex >= len(m.bars) {
		return e, ReasonNoM30POI
	}
	low, high := chosen.Low, chosen.High
	pip := s.cfg.pip()
	if pip <= 0 {
		return e, ReasonInvalidStopGeometry
	}
	if minWidth := s.cfg.EntryZoneMinimumWidthPips * pip; minWidth > 0 && high-low < minWidth-1e-9 {
		// Widen toward the CHoCH leg's 50% level (never toward the stop).
		legMid := (t.low + t.legHigh) / 2
		if target := math.Min(low+minWidth, legMid); target > high {
			high = target
			e.widened = true
		}
		if high-low < minWidth-1e-9 {
			return e, ReasonZoneBelowMinimumWidth
		}
	}
	e.low, e.high = low, high
	e.invalidation = math.Min(t.low, p.zone.Low)
	buffer := s.cfg.stopBuffer(t.atr, pip)
	e.stop = e.invalidation - buffer
	e.stopDistance = e.high - e.stop
	if !(e.stopDistance > 0) || e.stop >= e.low {
		return e, ReasonInvalidStopGeometry
	}
	if e.stopDistance > s.cfg.MaxStopD1ATR*d1.atr {
		return e, ReasonStopBeyondD1ATR
	}
	return e, ""
}

// timeframeContext is a nil-safe read of one frame of the market context.
func timeframeContext(ctx *analysiscontext.MarketContext, tf market.Timeframe) *analysiscontext.TimeframeContext {
	if ctx == nil {
		return nil
	}
	return ctx.Timeframes[tf]
}

// stopBuffer is the distance the stop sits beyond the invalidation: max(stop_buffer_m30_atr x M30 ATR, spread_multiple x the calibrated spread) (PR-MATH1).
func (c Config) stopBuffer(m30ATR, pip float64) float64 {
	return strategyutil.NoiseThreshold(c.StopBufferM30ATR, m30ATR, c.SpreadMultiple, c.SpreadPips*pip)
}
