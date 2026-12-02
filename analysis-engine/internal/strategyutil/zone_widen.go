package strategyutil

import (
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// EntryBandWidenedEvidence marks a candidate whose entry band was widened to the instrument's minimum entry zone (S4).
const EntryBandWidenedEvidence = "entry_band_widened_to_minimum"

// WidenBandToMinimum widens an entry band that is narrower than minPips to exactly minPips by moving its DISTAL edge (the one furthest from the market: the low of
// a BUY band, the high of a SELL band). The proximal edge, where the market arrives, is never moved, so the entry stays where the structure's reaction is.
//
// The stop is recomputed only outward: it must stay beyond the band by buffer (price units), so when the widened distal edge reaches or passes it the stop moves
// to distal -/+ buffer; a stop already beyond that is returned unchanged. The stop is never moved inward, and nothing here knows whether the result fits the
// instrument's stop cap: the caller applies StopBudget.Fit to the widened band, and a stop that no deeper entry can bring inside the cap is refused, never compressed.
//
// A band already at least minPips wide, or minPips <= 0, or pip <= 0, is returned as it is. It only computes: whether to widen, and what to do with the result, is
// the strategy's decision.
//
//	BUY  (proximal = high): low  = high - minPips x pip;  stop = min(stop, low  - buffer)
//	SELL (proximal = low):  high = low  + minPips x pip;  stop = max(stop, high + buffer)
func WidenBandToMinimum(direction market.Direction, low, high, stop, minPips, pip, buffer float64) (newLow, newHigh, newStop float64) {
	if !(minPips > 0) || !(pip > 0) || math.IsNaN(low) || math.IsNaN(high) || high < low {
		return low, high, stop
	}
	minimum := minPips * pip
	if high-low >= minimum-1e-12 {
		return low, high, stop
	}
	if buffer < 0 || math.IsNaN(buffer) {
		buffer = 0
	}
	if direction == market.Sell {
		high = low + minimum
		if stop < high+buffer {
			stop = high + buffer
		}
		return low, high, stop
	}
	low = high - minimum
	if stop > low-buffer {
		stop = low - buffer
	}
	return low, high, stop
}
