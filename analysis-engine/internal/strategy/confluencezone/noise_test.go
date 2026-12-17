package confluencezone

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/reaction"
)

// PR-MATH1: the minimum overlap, the minimum sweep and the entry slice are max(k x ATR, m x spread) of the ATR the engine reads.

func noiseConfig() Config {
	return Config{
		PipSize: 0.1, SpreadPips: 2,
		MinimumOverlapATR: 0.2, MinimumOverlapSpreadMultiple: 1,
		MinimumSweepATR: 0.2, MinimumSweepSpreadMultiple: 1,
		EntryMaxWidthATR: 0.5, EntryMaxWidthSpreadMultiple: 1,
		RejectionWickRatio: 0.25, RejectionCloseStrength: 0.6, MinimumRejectionRangeATR: 0.25,
		DisplacementBodyRatio: 0.6, DisplacementRangeATR: 0.5, DisplacementGradeATR: 1,
		InvalidationBufferATR: 0.5, MinimumTargetATR: 1, MinimumRewardRisk: 1.15, MaximumEntryATR: 2,
	}
}

func TestEntryWidthCapIsTheLargerOfTheAtrAndSpreadTerms(t *testing.T) {
	cfg := noiseConfig()
	if got := cfg.entryWidthCap(10, 0.1); math.Abs(got-5) > 1e-12 {
		t.Fatalf("ATR term 0.5 x 10 = 5 beats the 0.2 spread, got %v", got)
	}
	if got := cfg.entryWidthCap(20, 0.1); math.Abs(got-10) > 1e-12 {
		t.Fatalf("doubling the ATR doubles the cap, got %v", got)
	}
	if got := cfg.entryWidthCap(0.1, 0.1); math.Abs(got-0.2) > 1e-12 {
		t.Fatalf("a tiny ATR leaves the spread floor 2 pips = 0.2, got %v", got)
	}
	cfg.EntryMaxWidthATR, cfg.EntryMaxWidthSpreadMultiple = 0, 0
	if got := cfg.entryWidthCap(10, 0.1); got != 0 {
		t.Fatalf("no formula configured means the whole region, got %v", got)
	}
}

func TestGeometryCutsAWideRegionToTheResolvedSlice(t *testing.T) {
	cfg := noiseConfig()
	v := &view{bars: []market.Candle{{Open: 105, High: 106, Low: 101, Close: 104}}, targets: []float64{200}, price: 104}
	g, reason := v.geometry(cfg, 100, 110, 100, 100, 0, 0, 10, 0.1)
	if reason != "" {
		t.Fatal(reason)
	}
	if math.Abs((g.entryHigh-g.entryLow)-5) > 1e-9 {
		t.Fatalf("a 10-wide region cut to the 0.5 ATR slice 5, got %v", g.entryHigh-g.entryLow)
	}
	g2, _ := v.geometry(cfg, 100, 110, 100, 100, 0, 0, 20, 0.1)
	if math.Abs((g2.entryHigh-g2.entryLow)-10) > 1e-9 {
		t.Fatalf("twice the ATR admits the whole 10-wide region, got %v", g2.entryHigh-g2.entryLow)
	}
}

// A wick 1.0 through the far edge is a sweep only if the resolved minimum is <= 1.0; otherwise it is a wick rejection (the existing reason for a shallower sweep).
func TestASweepShallowerThanTheResolvedMinimumIsNotASweep(t *testing.T) {
	bar := market.Candle{Open: 102, High: 107, Low: 99, Close: 106}
	pattern := func(cfg Config, atr float64) string {
		v := &view{bars: []market.Candle{bar}}
		rx, reason := v.measure(cfg, 0, 0, 100, 110, atr)
		if reason != "" {
			t.Fatalf("atr %v: %s", atr, reason)
		}
		return string(rx.Pattern)
	}
	cfg := noiseConfig()
	if got := pattern(cfg, 4); got != string(reaction.TypeSweepReclaim) {
		t.Fatalf("0.2 x 4 = 0.8 <= 1.0 is a sweep, got %q", got)
	}
	if got := pattern(cfg, 8); got != string(reaction.TypeWickRejection) {
		t.Fatalf("0.2 x 8 = 1.6 > 1.0 is no sweep, got %q", got)
	}
	// the spread floor binds when the ATR is tiny: 2 pips of 0.1 = 0.2 here, and with a 15-pip floor the same wick is shallower than the minimum
	cfg.MinimumSweepATR = 0
	if got := pattern(cfg, 4); got != string(reaction.TypeSweepReclaim) {
		t.Fatalf("a 0.2 spread floor admits a 1.0 sweep, got %q", got)
	}
	cfg.SpreadPips = 15
	if got := pattern(cfg, 4); got != string(reaction.TypeWickRejection) {
		t.Fatalf("a 1.5 spread floor refuses a 1.0 sweep, got %q", got)
	}
}
