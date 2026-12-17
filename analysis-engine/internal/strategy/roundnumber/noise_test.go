package roundnumber

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-MATH1: every threshold is max(k x ATR, multiple x spread), published in pips and in ATR. production() expresses the v1 fixed pips as the spread term; these tests
// move to the ATR term and back.

// volatileSeries is series() with the quiet base `scale` times as wide, so the ATR before the tail scales with it.
func volatileSeries(level0 float64, base int, scale float64, tail []bar) []market.Candle {
	out := series(level0, base, tail)
	for i := 0; i < base; i++ {
		out[i].High = level0 + 1.5*scale
		out[i].Low = level0 - 1.5*scale
	}
	return out
}

func atrAt(s []market.Candle, i int) float64 {
	w := indicator.NewWilderWindow(s, 14, 140)
	v, _ := w.At(i)
	return v
}

func TestSweepFloorIsTheAtrTermWhenItBinds(t *testing.T) {
	cfg := production()
	cfg.MinimumSweepATR, cfg.MinimumSweepSpreadMultiple = 0.2, 0.001
	s := only(t, detectAt(cfg, series(4005, 170, sweepTail), nil), KindSweepReclaim, market.Buy)
	if math.Abs(s.SweepThresholdATR-0.2) > 1e-9 {
		t.Fatalf("sweep floor %v ATR, want the 0.2 ATR term", s.SweepThresholdATR)
	}
	atr := atrAt(series(4005, 170, sweepTail), 174)
	near(t, "sweep floor pips = 0.2 x ATR at the sweep candle", s.SweepThresholdPips, 0.2*atr/cfg.PipSize)
}

func TestSweepFloorIsTheSpreadTermWhenTheAtrTermIsTiny(t *testing.T) {
	cfg := production()
	cfg.MinimumSweepATR, cfg.MinimumSweepSpreadMultiple, cfg.SpreadPips = 1e-6, 3, 1
	s := only(t, detectAt(cfg, series(4005, 170, sweepTail), nil), KindSweepReclaim, market.Buy)
	near(t, "sweep floor pips", s.SweepThresholdPips, 3)
}

// A sweep of 10 pips is shallower than a 12-pip resolved floor: no stop-run setup.
func TestAShallowerSweepThanTheResolvedMinimumIsNotASetup(t *testing.T) {
	cfg := production()
	cfg.MinimumSweepSpreadMultiple, cfg.MaximumSweepSpreadMultiple = 12, 40
	a := detectAt(cfg, series(4005, 170, sweepTail), nil)
	for _, s := range a.Setups {
		if s.Kind == KindSweepReclaim {
			t.Fatalf("a 10-pip sweep passed a 12-pip floor: %+v", s)
		}
	}
	cfg.MinimumSweepSpreadMultiple = 9
	only(t, detectAt(cfg, series(4005, 170, sweepTail), nil), KindSweepReclaim, market.Buy)
}

// The sweep ceiling refuses a sweep deeper than it with the existing reason.
func TestADeeperSweepThanTheResolvedCeilingIsRefused(t *testing.T) {
	cfg := production()
	cfg.MaximumSweepSpreadMultiple = 9 // the sweep is 10 pips deep
	a := detectAt(cfg, series(4005, 170, sweepTail), nil)
	if len(a.Setups) != 0 {
		t.Fatalf("a 10-pip sweep passed a 9-pip ceiling: %+v", a.Setups)
	}
	found := false
	for _, r := range a.Rejections {
		found = found || r.Reason == "sweep_too_deep"
	}
	if !found {
		t.Fatalf("want sweep_too_deep, got %+v", a.Rejections)
	}
}

// Doubling the volatility of the same fixture doubles the ATR and with it the resolved threshold in pips; in ATR it does not move.
func TestResolvedThresholdsScaleWithTheAtr(t *testing.T) {
	cfg := production()
	cfg.MinimumSweepATR, cfg.MinimumSweepSpreadMultiple = 0.1, 0.001
	cfg.StopBufferATR, cfg.StopBufferSpreadMultiple = 0.2, 0.001
	one := volatileSeries(4005, 170, 1, sweepTail)
	two := volatileSeries(4005, 170, 2, sweepTail)
	a := only(t, detectAt(cfg, one, nil), KindSweepReclaim, market.Buy)
	b := only(t, detectAt(cfg, two, nil), KindSweepReclaim, market.Buy)
	ratio := atrAt(two, 174) / atrAt(one, 174)
	if ratio < 1.3 {
		t.Fatalf("fixture did not raise the ATR: %v", ratio)
	}
	near(t, "sweep floor pips scale with the sweep-candle ATR", b.SweepThresholdPips/a.SweepThresholdPips, ratio)
	near(t, "sweep floor in ATR is the k", b.SweepThresholdATR, a.SweepThresholdATR)
	near(t, "stop buffer in ATR is the k", b.StopBufferATR, 0.2)
}

// The stop buffer is max(k x ATR, multiple x spread); the stop is that far beyond the manipulation extreme (3999.0).
func TestStopBufferIsTheLargerTermAndTheStopStaysBeyondStructure(t *testing.T) {
	cfg := production()
	cfg.StopBufferATR, cfg.StopBufferSpreadMultiple, cfg.SpreadPips = 0.001, 7, 1
	s := only(t, detectAt(cfg, series(4005, 170, sweepTail), nil), KindSweepReclaim, market.Buy)
	near(t, "buffer pips (the spread term)", s.StopBufferPips, 7)
	near(t, "stop beyond the extreme by the buffer", s.Stop, 3999.0-0.7)
	cfg.StopBufferATR, cfg.StopBufferSpreadMultiple = 0.5, 0.001
	s = only(t, detectAt(cfg, series(4005, 170, sweepTail), nil), KindSweepReclaim, market.Buy)
	near(t, "buffer in ATR (the ATR term)", s.StopBufferATR, 0.5)
	if !(s.Stop < 3999.0) {
		t.Fatalf("the stop %v is not beyond the structure extreme 3999.0", s.Stop)
	}
}

// The accepted-break kind: break buffer and retest tolerance are published as resolved.
func TestBreakBufferAndRetestToleranceAreResolved(t *testing.T) {
	cfg := production()
	cfg.BreakBufferATR, cfg.BreakBufferSpreadMultiple = 0.2, 0.001
	cfg.RetestToleranceATR, cfg.RetestToleranceSpreadMultiple = 0.1, 0.001
	s := only(t, detectAt(cfg, series(3996, 170, breakTail), nil), KindBreakRetest, market.Buy)
	near(t, "break buffer in ATR", s.BreakThresholdATR, 0.2)
	near(t, "retest tolerance in ATR", s.RetestToleranceThresholdATR, 0.1)
	near(t, "entry low = handle less the tolerance", s.EntryLow, 4000-s.RetestToleranceThresholdPips*cfg.PipSize)
}
