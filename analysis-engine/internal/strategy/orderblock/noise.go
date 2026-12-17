package orderblock

import (
	"math"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// frameATR is the simple ATR of the structure frame's last closed bar, the volatility the entry-width formula is a multiple of. A frame whose series has no value
// falls back to its detector ATR; 0 means the frame has no ATR at all.
func frameATR(f *analysiscontext.LegacyFrame) float64 {
	if f == nil {
		return 0
	}
	for i := len(f.ATR) - 1; i >= 0; i-- {
		if v := f.ATR[i]; v > 0 && !math.IsNaN(v) && !math.IsInf(v, 0) {
			return v
		}
	}
	if v := f.DetectorATR; v > 0 && !math.IsNaN(v) && !math.IsInf(v, 0) {
		return v
	}
	return 0
}

// entryWidthCap is the widest proximal slice of a zone of this frame that may be entered, max(k x ATR, m x spread) (PR-MATH1); 0 means no cap (no ATR and no spread to
// measure with).
func (c Config) entryWidthCap(atr float64) float64 {
	return strategyutil.NoiseThreshold(c.EntryMaxWidthATR, atr, c.EntryMaxWidthSpreadMultiple, c.SpreadPips*c.PipSize)
}

// widthCapOrUnbounded is the entry planner's maximum band width: an unmeasurable cap (0) bounds nothing.
func widthCapOrUnbounded(cap float64) float64 {
	if cap > 0 {
		return cap
	}
	return math.Inf(1)
}

// measureEntryWidthCap publishes the resolved entry slice in pips and in ATR of the zone's frame (0 when the frame had no cap).
func measureEntryWidthCap(m interface{ Measure(string, float64) }, in instance, pip float64) {
	if !(pip > 0) {
		return
	}
	m.Measure("threshold_entry_width_cap_pips", in.EntryWidthCap/pip)
	if in.FrameATR > 0 {
		m.Measure("threshold_entry_width_cap_atr", in.EntryWidthCap/in.FrameATR)
	}
}
