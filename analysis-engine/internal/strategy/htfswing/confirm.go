package htfswing

import (
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/liquidity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// The M5 confirmation patterns, in the vocabulary of the shared reaction schema. rejection_choch is the M5 CHoCH the spec prefers.
const (
	patternCHoCH         = "rejection_choch"
	patternSweepReclaim  = "sweep_reclaim"
	patternStrongReclaim = "strong_reclaim"
	patternWickRejection = "wick_rejection"
	patternEngulfing     = "engulfing"
)

// episodeEnd is how the scan of the M5 bars after the M30 trigger ended.
type episodeEnd int

const (
	episodeOpen        episodeEnd = iota // still waiting (no touch yet, or a touch whose window is open)
	episodeInvalidated                   // an M5 or M30 close below the invalidation
	episodeRanAway                       // price reached TP1 before ever returning to the zone
)

// m5Scan is everything the M5 bars after the trigger say about the setup.
type m5Scan struct {
	confirmations []confirmation
	// noConfirmation counts the touches whose window passed without a confirmation, with the touch times (each is one attempt of the funnel).
	noConfirmation []int64
	// touches are the open times of every M5 bar that started an attempt.
	touches []int64
	end     episodeEnd
	endTime int64
}

// scanM5 walks the M5 bars that opened at or after the M30 trigger's close, in order. A closed M5 bar that trades into the entry zone is a touch; within
// m5_confirmation_window_bars after it (the touch bar included) the first M5 CHoCH or reaction pattern in the bias direction confirms, provided no M5 close was
// below the invalidation. A window that passes without a confirmation is counted and the scan goes back to waiting for the next touch. After a confirmation the
// next one is looked for only m5_retry_after_minutes later (the freshness window the Algo Bot holds a published plan for), so a lapsed plan is retried and a live
// one is never repeated. tp1 is the first target's price: reaching it before the zone was ever touched ends the setup (ran_away).
func (s *Strategy) scanM5(v *view, t trigger, e entryZone, tp1 float64) m5Scan {
	m5 := v.m5
	var out m5Scan
	start := m5.firstAtOrAfter(t.chochClose)
	touched := false
	// A close below the invalidation on M30 ends the setup, whatever M5 says.
	for i := t.chochIndex + 1; i < len(v.m30.bars); i++ {
		if v.m30.bars[i].Close < e.invalidation {
			out.end, out.endTime = episodeInvalidated, v.m30.closeTime(i)
			return out
		}
	}
	retryNotBefore := int64(0)
	for i := start; i < len(m5.bars); i++ {
		bar := m5.bars[i]
		if bar.Close < e.invalidation {
			out.end, out.endTime = episodeInvalidated, m5.closeTime(i)
			return out
		}
		if len(out.confirmations) == 0 && !touched && bar.High >= tp1 {
			out.end, out.endTime = episodeRanAway, m5.closeTime(i)
			return out
		}
		if bar.Time < retryNotBefore {
			continue
		}
		if !(bar.Low <= e.high && bar.High >= e.low) {
			continue
		}
		touched = true
		out.touches = append(out.touches, bar.Time)
		// The touch bar and the bars after it, within the window.
		end := minInt(len(m5.bars)-1, i+s.cfg.M5ConfirmationWindowBars-1)
		confirmedAt := -1
		for k := i; k <= end; k++ {
			if m5.bars[k].Close < e.invalidation {
				out.end, out.endTime = episodeInvalidated, m5.closeTime(k)
				return out
			}
			if c, ok := s.confirmsAt(v, i, k, e); ok {
				c.touchIndex, c.touchTime = i, bar.Time
				out.confirmations = append(out.confirmations, c)
				confirmedAt = k
				break
			}
		}
		switch {
		case confirmedAt >= 0:
			retryNotBefore = m5.bars[confirmedAt].Time + int64(s.cfg.M5RetryAfterMinutes)*60
			i = confirmedAt
		case i+s.cfg.M5ConfirmationWindowBars-1 <= len(m5.bars)-1:
			// The window is complete and empty: one more failed attempt. The scan resumes after the window.
			out.noConfirmation = append(out.noConfirmation, bar.Time)
			i = i + s.cfg.M5ConfirmationWindowBars - 1
		default:
			// The window is still open at the latest bar: the attempt is in progress.
			return out
		}
	}
	return out
}

// confirmsAt reports whether the M5 bar k confirms the touch at index touch: the preferred M5 CHoCH, else one of the reaction patterns.
func (s *Strategy) confirmsAt(v *view, touch, k int, e entryZone) (confirmation, bool) {
	m5 := v.m5
	bar := m5.bars[k]
	atr, atrOK := m5.atrAt(k)
	// M5 CHoCH: a close above the last confirmed M5 swing high formed before the low printed after the touch.
	if k > touch {
		if low := m5.lowestLow(touch, k-1); low >= 0 && low < k {
			var level *structure.Swing
			highs := m5.swingsOf(structure.SwingHigh)
			for i := range highs {
				h := &highs[i]
				if h.Time < m5.bars[low].Time && h.ConfirmedAt <= bar.Time && (level == nil || h.Time > level.Time) {
					level = h
				}
			}
			if level != nil && bar.Close > float64(level.Price) {
				c := confirmation{index: k, time: bar.Time, kind: patternCHoCH, level: float64(level.Price)}
				if atrOK {
					c.reactionBody = bar.Body() / atr
				}
				s.refine(v, low, k, e, &c)
				return c, true
			}
		}
	}
	// Reaction patterns, read on M5 as the zone strategies read them.
	if grabbed(v, k) {
		return confirmation{index: k, time: bar.Time, kind: patternSweepReclaim, reactionBody: bodyOver(bar.Body(), atr, atrOK)}, true
	}
	if bar.Low < e.low && bar.Close >= e.low && bar.Close > bar.Open {
		return confirmation{index: k, time: bar.Time, kind: patternStrongReclaim, reactionBody: bodyOver(bar.Body(), atr, atrOK)}, true
	}
	if wickRejection(bar.Open, bar.High, bar.Low, bar.Close) {
		return confirmation{index: k, time: bar.Time, kind: patternWickRejection, reactionBody: bodyOver(bar.Body(), atr, atrOK)}, true
	}
	if k > 0 && engulfing(m5.bars[k], m5.bars[k-1], atr, atrOK, s.cfg.EngulfingMinimumRangeATR) {
		return confirmation{index: k, time: bar.Time, kind: patternEngulfing, reactionBody: bodyOver(bar.Body(), atr, atrOK)}, true
	}
	return confirmation{}, false
}

func bodyOver(body, atr float64, ok bool) float64 {
	if !ok || atr <= 0 {
		return 0
	}
	return body / atr
}

// grabbed reports a liquidity grab on M5 bar k: the bar's low swept a confirmed M5 swing low that was still unswept, and the same bar closed back above it
// (liquidity.DetectSweep and DetectReclaim on a pool built from the swing).
func grabbed(v *view, k int) bool {
	m5 := v.m5
	for _, sw := range m5.swingsOf(structure.SwingLow) {
		if sw.ConfirmedAt >= m5.bars[k].Time {
			continue
		}
		pool := liquidity.PoolFromSwing(sw, 0, 0)
		_, sweptIndex, found := liquidity.DetectSweep(m5.bars, m5.firstAtOrAfter(sw.ConfirmedAt), pool)
		if !found || sweptIndex != k {
			continue
		}
		if _, reclaimed := liquidity.DetectReclaim(m5.bars, k, 0, pool); reclaimed {
			return true
		}
	}
	return false
}

// wickRejection: the rejecting (lower) wick is at least the body and the bar closes up, in its upper third.
func wickRejection(open, high, low, close float64) bool {
	rng := high - low
	if rng <= 0 {
		return false
	}
	body := math.Abs(close - open)
	lower := math.Min(open, close) - low
	return lower >= body && close > open && close >= high-rng/3
}

// engulfing: this bar's body fully engulfs the prior bar's body, the prior bar was a doji or bearish, the bar has real range and closes up.
func engulfing(c, prior market.Candle, atr float64, atrOK bool, minimumRangeATR float64) bool {
	bodyLow, bodyHigh := math.Min(c.Open, c.Close), math.Max(c.Open, c.Close)
	priorLow, priorHigh := math.Min(prior.Open, prior.Close), math.Max(prior.Open, prior.Close)
	if bodyLow > priorLow || bodyHigh < priorHigh {
		return false
	}
	priorRange := math.Max(prior.High-prior.Low, 1e-12)
	priorOpposite := math.Abs(prior.Close-prior.Open)/priorRange < 0.1 || prior.Close < prior.Open-1e-12
	if !priorOpposite {
		return false
	}
	if atrOK && atr > 0 && (c.High-c.Low) < math.Max(0, minimumRangeATR)*atr {
		return false
	}
	return c.Close > c.Open
}

// refine is the M5 demand zone of the CHoCH leg when it lies inside the M30 entry zone: published as evidence (refined_entry) only; the entry stays the M30 zone.
func (s *Strategy) refine(v *view, lowIndex, k int, e entryZone, c *confirmation) {
	m5 := v.m5
	zones, _ := structure.FormSwingZonesDetailed(false, m5.bars, m5.series(), []structure.Leg{{Start: lowIndex, End: k}}, s.cfg.Zone)
	for i := range zones {
		z := zones[i]
		if z.TooWide || z.TooNarrow || z.Low < e.low || z.High > e.high {
			continue
		}
		c.refinedLow, c.refinedHigh, c.hasRefined = z.Low, z.High, true
		return
	}
}
