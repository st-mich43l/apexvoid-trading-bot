package ifvg

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-MATH1: the minimum gap is max(minimum_gap_atr x ATR, minimum_gap_spread_multiple x spread), published in pips and in ATR.

const t0 = int64(1_700_000_000)

// gapBars: a quiet frame whose bars are `rng` wide, then a bearish gap (bar a, a displacement bar b, bar c): the gap is 3.0 wide (30 pips) whatever the volatility.
func gapBars(rng float64) []market.Candle {
	var out []market.Candle
	tm := t0
	for i := 0; i < 60; i++ {
		out = append(out, market.Candle{Time: tm, Open: 4010, High: 4010 + rng/2, Low: 4010 - rng/2, Close: 4010.1, Volume: 1})
		tm += 300
	}
	for _, b := range [][4]float64{{4012, 4013, 4010, 4011}, {4010, 4010.5, 4002, 4003}, {4003, 4007, 4001, 4002}} {
		out = append(out, market.Candle{Time: tm, Open: b[0], High: b[1], Low: b[2], Close: b[3], Volume: 1})
		tm += 300
	}
	return out
}

func noiseCfg(k, multiple float64) Config {
	return Config{ATRLength: 14, ATRWindowBars: 140, PipSize: 0.1, SpreadPips: 1, MinimumGapATR: k, MinimumGapSpreadMultiple: multiple, MinimumOriginBodyATR: 0.1, MinimumOriginBody: 0.1}
}

func gapFound(cfg Config, bars []market.Candle) (gap, bool) {
	d := newDetector(cfg, bars, m5Seconds, bars)
	return d.gapAt(len(bars) - 1)
}

func TestMinimumGapIsTheAtrTermWhenItBinds(t *testing.T) {
	bars := gapBars(1)
	g, ok := gapFound(noiseCfg(0.5, 0.001), bars) // 0.5 x ATR(about 1.4) is well below the 3.0 gap
	if !ok {
		t.Fatal("the gap is wider than the resolved floor")
	}
	if math.Abs(g.MinimumWidth.ATR-0.5) > 1e-9 {
		t.Fatalf("floor %v ATR, want the 0.5 term", g.MinimumWidth.ATR)
	}
	if _, ok := gapFound(noiseCfg(3, 0.001), bars); ok {
		t.Fatal("a 3-ATR floor must refuse a gap of about 2 ATR")
	}
}

// The same gap in a market twice as noisy is a smaller gap in ATR: the resolved floor in pips doubles and the gap no longer clears it.
func TestMinimumGapScalesWithTheAtr(t *testing.T) {
	cfg := noiseCfg(1, 0.001)
	one, two := gapBars(1), gapBars(2)
	a, okA := gapFound(cfg, one)
	b, okB := gapFound(cfg, two)
	if !okA {
		t.Fatal("the gap clears a 1-ATR floor in the quiet market")
	}
	d1, d2 := newDetector(cfg, one, m5Seconds, one), newDetector(cfg, two, m5Seconds, two)
	atr1, _ := d1.atr.At(len(one) - 1)
	atr2, _ := d2.atr.At(len(two) - 1)
	if !okB {
		t.Fatal("the gap still clears a 1-ATR floor in the noisy market (about 28 pips)")
	}
	if math.Abs(b.MinimumWidth.Pips/a.MinimumWidth.Pips-atr2/atr1) > 1e-6 || atr2/atr1 < 1.2 {
		t.Fatalf("floor %v -> %v pips for an ATR ratio of %v", a.MinimumWidth.Pips, b.MinimumWidth.Pips, atr2/atr1)
	}
	cfg.MinimumGapATR = 1.6
	if _, ok := gapFound(cfg, two); ok {
		t.Fatal("a doubled ATR must refuse the same 30-pip gap")
	}
}

func TestMinimumGapSpreadFloorBindsWhenTheAtrTermIsTiny(t *testing.T) {
	bars := gapBars(1)
	if _, ok := gapFound(noiseCfg(1e-6, 31), bars); ok {
		t.Fatal("a 31-pip spread floor must refuse a 30-pip gap")
	}
	g, ok := gapFound(noiseCfg(1e-6, 29), bars)
	if !ok || math.Abs(g.MinimumWidth.Pips-29) > 1e-9 {
		t.Fatalf("the 29-pip spread floor admits the gap and is published as 29 pips: %v %+v", ok, g.MinimumWidth)
	}
}
