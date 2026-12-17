package strategyutil

import (
	"math"
	"testing"
)

func TestNoiseThresholdIsTheLargerOfAtrAndSpread(t *testing.T) {
	cases := []struct {
		name                        string
		k, atr, multiple, spread, w float64
	}{
		{"atr binds", 0.18, 10, 1, 0.5, 1.8},
		{"spread binds when the atr is tiny", 0.18, 0.1, 2, 0.5, 1.0},
		{"doubling the atr doubles the atr term", 0.18, 20, 1, 0.5, 3.6},
		{"no spread", 0.18, 10, 1, 0, 1.8},
		{"nan atr is no atr", 0.18, math.NaN(), 1, 0.5, 0.5},
		{"zero everything", 0, 0, 0, 0, 0},
	}
	for _, c := range cases {
		if got := NoiseThreshold(c.k, c.atr, c.multiple, c.spread); math.Abs(got-c.w) > 1e-12 {
			t.Errorf("%s: %v, want %v", c.name, got, c.w)
		}
	}
}
