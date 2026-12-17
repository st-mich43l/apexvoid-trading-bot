package htfswing

import (
	"math"
	"testing"
)

// PR-MATH1: the stop buffer is max(k x M30 ATR, spread multiple x the calibrated spread); the spread is no longer a typical_spread_pips constant in the strategy block.
func TestStopBufferIsTheLargerOfTheAtrAndSpreadTerms(t *testing.T) {
	c := Config{StopBufferM30ATR: 0.5, SpreadMultiple: 3, SpreadPips: 1}
	if got := c.stopBuffer(10, 0.1); math.Abs(got-5) > 1e-12 {
		t.Fatalf("ATR term 0.5 x 10, got %v", got)
	}
	if got := c.stopBuffer(20, 0.1); math.Abs(got-10) > 1e-12 {
		t.Fatalf("doubling the ATR doubles the buffer, got %v", got)
	}
	if got := c.stopBuffer(0.1, 0.1); math.Abs(got-0.3) > 1e-12 {
		t.Fatalf("a tiny ATR leaves the 3 x 1 pip spread floor, got %v", got)
	}
}
