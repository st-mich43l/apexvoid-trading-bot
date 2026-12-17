package crt_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/crt"
)

// PR-MATH1: sweep, reclaim, structure-shift buffer and entry width cap are max(k x M5 ATR, multiple x spread), published in pips and in ATR.

func formula(sweepK, sweepM, reclaimK, reclaimM float64) map[string]any {
	return map[string]any{
		"minimum_sweep_atr": sweepK, "minimum_sweep_spread_multiple": sweepM, "minimum_reclaim_atr": reclaimK, "minimum_reclaim_spread_multiple": reclaimM,
	}
}

func noisier(s series, f float64) series {
	out := s
	out.m5 = append([]market.Candle(nil), s.m5...)
	for i := 0; i < m5Before; i++ {
		c := out.m5[i]
		out.m5[i].High, out.m5[i].Low = 3010+(c.High-3010)*f, 3010-(3010-c.Low)*f
	}
	return out
}

func atrAtTime(s series, ts int64) float64 {
	w := indicator.NewWilderWindow(s.m5, 14, 140)
	for i, c := range s.m5 {
		if c.Time == ts {
			v, _ := w.At(i)
			return v
		}
	}
	return math.NaN()
}

func TestSweepThresholdIsTheAtrTermWhenItBinds(t *testing.T) {
	s := build(basic())
	a := detect(t, xauParams(t, formula(0.2, 0.001, 0.05, 0.001)), s, market.H1)
	if len(a.Setups) != 1 {
		t.Fatalf("one setup, got %d (%s)", len(a.Setups), reasons(a))
	}
	got := a.Setups[0]
	if math.Abs(got.SweepThreshold.ATR-0.2) > 1e-9 {
		t.Fatalf("sweep floor %v ATR, want the 0.2 term", got.SweepThreshold.ATR)
	}
	want := 0.2 * atrAtTime(s, got.Sweep.BarTime) / pip
	if math.Abs(got.SweepThreshold.Pips-want) > 1e-6 {
		t.Fatalf("sweep floor %v pips, want 0.2 x ATR at the sweep = %v", got.SweepThreshold.Pips, want)
	}
}

func TestSweepThresholdSpreadFloorBindsWhenTheAtrTermIsTiny(t *testing.T) {
	a := detect(t, xauParams(t, formula(1e-6, 4, 0.05, 0.001)), build(basic()), market.H1)
	if len(a.Setups) != 1 || math.Abs(a.Setups[0].SweepThreshold.Pips-4) > 1e-6 {
		t.Fatalf("a 4-pip spread floor: %d setups, %+v", len(a.Setups), a.Setups)
	}
}

// The sweep of the fixture is 7 pips deep: an 8-pip resolved floor is not met, so there is no setup.
func TestAShallowerSweepThanTheResolvedFloorIsNotASetup(t *testing.T) {
	if a := detect(t, xauParams(t, formula(1e-6, 8, 0.05, 0.001)), build(basic()), market.H1); len(a.Setups) != 0 {
		t.Fatalf("a 7-pip sweep passed an 8-pip floor: %+v", a.Setups[0])
	}
	if a := detect(t, xauParams(t, formula(1e-6, 6, 0.05, 0.001)), build(basic()), market.H1); len(a.Setups) != 1 {
		t.Fatalf("a 7-pip sweep clears a 6-pip floor")
	}
}

// A noisier market (twice the range before the pattern) has a larger ATR: the same ATR multiple resolves to proportionally more pips.
func TestSweepThresholdScalesWithTheAtr(t *testing.T) {
	quiet, loud := build(basic()), noisier(build(basic()), 2)
	p := formula(0.05, 0.001, 0.02, 0.001)
	a := detect(t, xauParams(t, p), quiet, market.H1)
	b := detect(t, xauParams(t, p), loud, market.H1)
	if len(a.Setups) != 1 || len(b.Setups) != 1 {
		t.Fatalf("setups %d / %d (%s / %s)", len(a.Setups), len(b.Setups), reasons(a), reasons(b))
	}
	ratio := atrAtTime(loud, b.Setups[0].Sweep.BarTime) / atrAtTime(quiet, a.Setups[0].Sweep.BarTime)
	if ratio < 1.3 || math.Abs(b.Setups[0].SweepThreshold.Pips/a.Setups[0].SweepThreshold.Pips-ratio) > 1e-6 {
		t.Fatalf("threshold %v -> %v pips for an ATR ratio of %v", a.Setups[0].SweepThreshold.Pips, b.Setups[0].SweepThreshold.Pips, ratio)
	}
}

// The structure-shift buffer: the shift closes 4.0 - 3.5 = 5 pips beyond the swing high; a 6-pip buffer refuses it, a 4-pip one admits it.
func TestConfirmationBufferIsAFormulaToo(t *testing.T) {
	over := map[string]any{"confirmation_buffer_atr": 1e-6, "confirmation_buffer_spread_multiple": 6.0}
	if a := detect(t, xauParams(t, over), build(basic()), market.H1); len(a.Setups) != 0 {
		t.Fatalf("a 5-pip shift passed a 6-pip buffer")
	}
	over["confirmation_buffer_spread_multiple"] = 4.0
	a := detect(t, xauParams(t, over), build(basic()), market.H1)
	if len(a.Setups) != 1 || math.Abs(a.Setups[0].ConfirmationBuffer.Pips-4) > 1e-6 {
		t.Fatalf("a 4-pip buffer admits it and is published: %d setups", len(a.Setups))
	}
}

// The entry width cap cuts the band to the formula's width from the proximal edge and the instrument stop envelope still applies.
func TestEntryWidthCapIsAFormula(t *testing.T) {
	a := detect(t, xauParams(t, map[string]any{"entry_max_width_atr": 1e-6, "entry_max_width_spread_multiple": 30.0}), build(basic()), market.H1)
	if len(a.Setups) != 1 {
		t.Fatalf("one setup, got %d (%s)", len(a.Setups), reasons(a))
	}
	s := a.Setups[0]
	if width := (s.EntryHigh - s.EntryLow) / pip; width > 30+1e-6 || math.Abs(s.EntryWidthCap.Pips-30) > 1e-6 {
		t.Fatalf("band %v pips, cap published %v pips", width, s.EntryWidthCap.Pips)
	}
	_ = crt.ID
}
