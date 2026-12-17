package supply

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

// The frame's ATR doubles, the slice doubles: the same 3.0-wide zone is cut to 0.5 ATR of its own frame.
func TestTheClippedSliceScalesWithTheFramesAtr(t *testing.T) {
	width := func(atr float64, spreadMultiple float64) float64 {
		s := testStrategy()
		s.cfg.EntryMaxWidthATR, s.cfg.EntryMaxWidthSpreadMultiple, s.cfg.SpreadPips = 0.5, spreadMultiple, 1
		frame := wideSupplyFrame()
		for i := range frame.ATR {
			frame.ATR[i] = atr
		}
		instances, _, _ := read(t, s, frame)
		if len(instances) != 1 {
			t.Fatalf("atr %v: %d instances", atr, len(instances))
		}
		in := instances[0]
		if !in.EntryClipped || math.Abs(in.EntryWidthCap-(in.High-in.Low)) > 1e-9 || math.Abs(in.FrameATR-atr) > 1e-12 {
			t.Fatalf("atr %v: clipped %v cap %v band %v frame ATR %v", atr, in.EntryClipped, in.EntryWidthCap, in.High-in.Low, in.FrameATR)
		}
		return in.High - in.Low
	}
	one, two := width(1.2, 0.001), width(2.4, 0.001)
	if math.Abs(one-0.6) > 1e-9 || math.Abs(two-1.2) > 1e-9 {
		t.Fatalf("0.5 x ATR of 1.2 and 2.4 should be 0.6 and 1.2, got %v and %v", one, two)
	}
	// a tiny k leaves the spread floor: 1 pip x 8 = 0.8 of price
	if got := width(1.2, 8); math.Abs(got-0.8) > 1e-9 {
		t.Fatalf("spread floor 0.8, got %v", got)
	}
}
