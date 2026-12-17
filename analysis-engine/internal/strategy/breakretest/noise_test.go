package breakretest

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-MATH1: the level cluster tolerance is max(level_cluster_atr x ATR, level_cluster_spread_multiple x spread): two pivot highs 0.6 apart are one level when the
// tolerance reaches them and two single touches (no level) when it does not.

func quietBars(n int, rng float64) []market.Candle {
	out := make([]market.Candle, n)
	for i := range out {
		out[i] = market.Candle{Time: int64(1_700_000_000 + i*300), Open: 4005, High: 4005 + rng/2, Low: 4005 - rng/2, Close: 4005.1, Volume: 1}
	}
	// the break: a close well above the two pivot highs
	out[n-1] = market.Candle{Time: out[n-1].Time, Open: 4009, High: 4014, Low: 4008.5, Close: 4013, Volume: 1}
	return out
}

func levelDetector(bars []market.Candle, k, multiple float64) *detector {
	cfg := Config{
		LevelClusterATR: k, LevelClusterSpreadMultiple: multiple, BreakBufferATR: 0.001, BreakBufferSpreadMultiple: 0.001, SpreadPips: 1, PipSize: 0.1,
		LevelMinTouches: 2, LevelSpanMultiple: 3, ReferenceLookback: 120, PreBreakBars: 3, LineMinSpanBars: 10_000,
	}
	d := &detector{cfg: cfg, bars: bars, pip: 0.1, period: 300, e: len(bars) - 1,
		ph: []pivot{{index: 5, conf: 7, price: 4010.0}, {index: 12, conf: 14, price: 4010.6}}}
	return d
}

func levels(d *detector, atr float64) int {
	n := 0
	for _, r := range d.referencesBrokenAt(len(d.bars)-1, atr) {
		if r.Reference.Kind == KindKeyLevel {
			n++
		}
	}
	return n
}

func TestLevelClusterToleranceIsTheAtrTermWhenItBinds(t *testing.T) {
	bars := quietBars(40, 1)
	if got := levels(levelDetector(bars, 0.4, 0.001), 1.0); got != 0 {
		t.Fatalf("a 0.4 ATR tolerance (0.4) does not reach pivots 0.6 apart: %d levels", got)
	}
	if got := levels(levelDetector(bars, 0.9, 0.001), 1.0); got != 1 {
		t.Fatalf("a 0.9 ATR tolerance (0.9) joins them: %d levels", got)
	}
}

// The same 0.4-ATR tolerance in a market whose ATR is twice as large is a tolerance twice as wide in price: it now joins the two pivots.
func TestLevelClusterToleranceScalesWithTheAtr(t *testing.T) {
	d := levelDetector(quietBars(40, 1), 0.4, 0.001)
	if levels(d, 1.0) != 0 || levels(d, 2.0) != 1 {
		t.Fatalf("levels at ATR 1.0: %d, at ATR 2.0: %d", levels(d, 1.0), levels(d, 2.0))
	}
}

func TestLevelClusterToleranceSpreadFloorBindsWhenTheAtrIsTiny(t *testing.T) {
	d := levelDetector(quietBars(40, 1), 0.4, 7) // 7 x 1 pip = 0.7 price, above the 0.6 apart
	if got := levels(d, 0.05); got != 1 {
		t.Fatalf("the spread floor (0.7) joins pivots 0.6 apart when the ATR term is 0.02: %d levels", got)
	}
}

func TestBreakBufferIsTheLargerOfTheTwoTerms(t *testing.T) {
	d := levelDetector(quietBars(40, 1), 0.4, 0.001)
	d.cfg.BreakBufferATR, d.cfg.BreakBufferSpreadMultiple = 0.2, 3
	if got := d.breakBuffer(10); math.Abs(got-2.0) > 1e-12 {
		t.Fatalf("0.2 x ATR 10 = 2.0 binds over 3 x 0.1: %v", got)
	}
	if got := d.breakBuffer(0.1); math.Abs(got-0.3) > 1e-12 {
		t.Fatalf("the 3-pip spread term (0.3) binds when 0.2 x ATR is 0.02: %v", got)
	}
}
