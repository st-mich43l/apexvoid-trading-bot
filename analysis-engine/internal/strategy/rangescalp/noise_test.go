package rangescalp

import (
	"math"
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-MATH1: the entry band is max(k x ATR, m x spread) wide.
func bandPips(t *testing.T, k, m, spread, atr float64) float64 {
	t.Helper()
	s := testStrategy(t)
	s.cfg.EntryWidthATR, s.cfg.EntryWidthSpreadMultiple, s.cfg.SpreadPips = k, m, spread
	sig := signalFor(market.Sell, 35, s.cfg)
	sig.ATR = atr
	c, reason := s.candidate(&analysiscontext.MarketContext{Symbol: "XAU"}, []market.Candle{{Time: 1_700_000_000}}, sig)
	if reason != "" {
		t.Fatalf("k %v m %v spread %v atr %v: refused %s", k, m, spread, atr, reason)
	}
	return (float64(c.Entry.High) - float64(c.Entry.Low)) / s.cfg.PipSize
}

func TestEntryBandIsTheLargerOfTheAtrAndSpreadTerms(t *testing.T) {
	if got := bandPips(t, 0.5, 0.001, 1, 1); math.Abs(got-5) > 1e-6 {
		t.Fatalf("ATR term 0.5 x 1.0 = 5 pips, got %v", got)
	}
	if got := bandPips(t, 0.5, 0.001, 1, 1.5); math.Abs(got-7.5) > 1e-6 {
		t.Fatalf("a 1.5x ATR gives a 1.5x band, got %v", got)
	}
	if got := bandPips(t, 1e-9, 8, 1, 1); math.Abs(got-8) > 1e-6 {
		t.Fatalf("a tiny ATR term leaves the spread floor 8 x 1 pip, got %v", got)
	}
	if got := bandPips(t, 0.5, 3, 1, 1); math.Abs(got-5) > 1e-6 {
		t.Fatalf("the larger term wins, got %v", got)
	}
}

func TestAnOversizeStopIsStillRefusedWhateverTheBand(t *testing.T) {
	s := testStrategy(t)
	s.cfg.EntryWidthATR, s.cfg.EntryWidthSpreadMultiple, s.cfg.SpreadPips = 1e-9, 4, 1
	_, reason := s.candidate(&analysiscontext.MarketContext{Symbol: "XAU"}, []market.Candle{{Time: 1_700_000_000}}, signalFor(market.Sell, 48, s.cfg))
	if reason != ReasonStopOverCap {
		t.Fatalf("a 48-pip structural stop must refuse with %q, got %q", ReasonStopOverCap, reason)
	}
}
