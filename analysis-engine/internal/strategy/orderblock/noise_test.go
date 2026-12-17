package orderblock

import (
	"math"
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
)

// PR-MATH1: the entry slice of a wide zone is max(k x the structure frame's ATR, m x spread), not the instrument's fixed price width.

func noiseCfg() Config {
	return Config{PipSize: 0.1, SpreadPips: 2, EntryMaxWidthATR: 0.5, EntryMaxWidthSpreadMultiple: 1}
}

func TestEntryWidthCapIsTheLargerOfTheAtrAndSpreadTerms(t *testing.T) {
	c := noiseCfg()
	for _, tc := range []struct{ atr, want float64 }{{10, 5}, {20, 10}, {0.1, 0.2}} { // ATR term; doubled ATR doubles it; a tiny ATR leaves the 2-pip spread floor
		if got := c.entryWidthCap(tc.atr); math.Abs(got-tc.want) > 1e-12 {
			t.Fatalf("atr %v: cap %v, want %v", tc.atr, got, tc.want)
		}
	}
	if got := c.entryWidthCap(0); math.Abs(got-0.2) > 1e-12 {
		t.Fatalf("a frame without ATR keeps the spread term, got %v", got)
	}
	c.SpreadPips = 0
	if got := c.entryWidthCap(0); got != 0 {
		t.Fatalf("nothing to measure with means no cap, got %v", got)
	}
	if got := widthCapOrUnbounded(0); !math.IsInf(got, 1) {
		t.Fatalf("an absent cap bounds nothing in the planner, got %v", got)
	}
}

func TestFrameATRIsTheLastClosedBarsAtr(t *testing.T) {
	f := &analysiscontext.LegacyFrame{ATR: []float64{1, 2, 3, math.NaN()}, DetectorATR: 9}
	if got := frameATR(f); got != 3 {
		t.Fatalf("last valid ATR of the series, got %v", got)
	}
	if got := frameATR(&analysiscontext.LegacyFrame{ATR: []float64{math.NaN()}, DetectorATR: 9}); got != 9 {
		t.Fatalf("no series value falls back to the detector ATR, got %v", got)
	}
	if got := frameATR(nil); got != 0 {
		t.Fatalf("no frame, no ATR, got %v", got)
	}
}
