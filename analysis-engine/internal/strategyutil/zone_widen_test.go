package strategyutil

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

func TestWidenBandToMinimumMovesTheDistalEdgeOfABuy(t *testing.T) {
	// A 12-pip band 4000.00-4001.20 with the stop 25 pips under the proximal edge, a 30-pip minimum: low becomes 3998.20 and the stop falls under it by the buffer.
	low, high, stop := WidenBandToMinimum(market.Buy, 4000.00, 4001.20, 3998.70, 30, 0.1, 0.5)
	if math.Abs(high-4001.20) > 1e-9 || math.Abs(low-3998.20) > 1e-9 || math.Abs(stop-3997.70) > 1e-9 {
		t.Fatalf("buy: got %.2f-%.2f stop %.2f", low, high, stop)
	}
	// A stop already beyond the widened band by more than the buffer is never moved.
	_, _, kept := WidenBandToMinimum(market.Buy, 4000.00, 4001.20, 3990.00, 30, 0.1, 0.5)
	if kept != 3990.00 {
		t.Fatalf("a deeper stop stays where structure put it: %.2f", kept)
	}
}

func TestWidenBandToMinimumIsTheExactMirrorForASell(t *testing.T) {
	low, high, stop := WidenBandToMinimum(market.Sell, 4000.00, 4001.20, 4002.70, 30, 0.1, 0.5)
	if math.Abs(low-4000.00) > 1e-9 || math.Abs(high-4003.00) > 1e-9 || math.Abs(stop-4003.50) > 1e-9 {
		t.Fatalf("sell: got %.2f-%.2f stop %.2f", low, high, stop)
	}
	_, _, kept := WidenBandToMinimum(market.Sell, 4000.00, 4001.20, 4012.00, 30, 0.1, 0.5)
	if kept != 4012.00 {
		t.Fatalf("a farther stop stays: %.2f", kept)
	}
	// Mirror symmetry: negating the prices of a BUY gives the SELL result negated.
	bl, bh, bs := WidenBandToMinimum(market.Buy, -4001.20, -4000.00, -4002.70, 30, 0.1, 0.5)
	if math.Abs(bl+4003.00) > 1e-9 || math.Abs(bh+4000.00) > 1e-9 || math.Abs(bs+4003.50) > 1e-9 {
		t.Fatalf("mirror: %.2f-%.2f stop %.2f", bl, bh, bs)
	}
}

func TestWidenBandToMinimumLeavesWideEnoughAndUnconfiguredBandsAlone(t *testing.T) {
	for name, args := range map[string][5]float64{
		"already 30 pips": {4000, 4003, 3990, 30, 0.1},
		"wider":           {4000, 4004, 3990, 30, 0.1},
		"no minimum":      {4000, 4001, 3990, 0, 0.1},
		"no pip":          {4000, 4001, 3990, 30, 0},
	} {
		low, high, stop := WidenBandToMinimum(market.Buy, args[0], args[1], args[2], args[3], args[4], 0.5)
		if low != args[0] || high != args[1] || stop != args[2] {
			t.Errorf("%s: changed to %v-%v stop %v", name, low, high, stop)
		}
	}
}

func TestWidenBandToMinimumNeverMovesTheStopInward(t *testing.T) {
	for _, dir := range []market.Direction{market.Buy, market.Sell} {
		for width := 0.0; width <= 2.9; width += 0.37 {
			for _, gap := range []float64{0.2, 1, 3, 8, 40} {
				low, high, stop := 4000.0, 4000.0+width, 0.0
				if dir == market.Buy {
					stop = low - gap
				} else {
					stop = high + gap
				}
				nl, nh, ns := WidenBandToMinimum(dir, low, high, stop, 30, 0.1, 0.5)
				if dir == market.Buy && (ns > stop || nh != high) || dir == market.Sell && (ns < stop || nl != low) {
					t.Fatalf("%s width %.2f gap %.1f: stop %.2f -> %.2f, proximal edge moved", dir, width, gap, stop, ns)
				}
				if math.Abs((nh-nl)-3.0) > 1e-9 {
					t.Fatalf("%s: widened band is %.4f wide, want 3.0", dir, nh-nl)
				}
			}
		}
	}
}
