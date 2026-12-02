package fvg

import (
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// S1: FVG publishes only on a rejecting candle; a gap nested in its own qualifying gap on a longer frame is the same thesis.

func s1View(cfg *Config, dir market.Direction, base float64, after ...market.Candle) *view {
	var bars []market.Candle
	for i := 0; i < 10; i++ {
		bars = append(bars, market.Candle{Time: int64(1_800_000_000 + i*300), Open: base, High: base + 0.5, Low: base - 0.5, Close: base})
	}
	bars = append(bars, after...)
	cfg.ConfirmationWindowBars, cfg.ConfirmationMaxAgeBars, cfg.MinimumWickRatio, cfg.EngulfingMinimumRangeATR = 3, 2, 0.4, 0.5
	return &view{frame: &analysiscontext.LegacyFrame{Bars: bars, ATR: make([]float64, len(bars))}, cfg: cfg, dir: dir, price: bars[len(bars)-1].Close, atr: 1.5}
}

func s1Bar(i int, open, high, low, close float64) market.Candle {
	return market.Candle{Time: int64(1_800_000_000 + (10+i)*300), Open: open, High: high, Low: low, Close: close}
}

// A gap 4299-4301 touched, for a SELL (price below it) and for a BUY (price above it), by a bar that closes inside it with no rejecting shape.
func TestABareTouchPublishesOnlyWhenConfirmationIsOptional(t *testing.T) {
	cases := map[market.Direction]struct {
		base float64
		bare market.Candle
	}{
		market.Sell: {4295, s1Bar(0, 4299.7, 4300.2, 4299.6, 4300.0)},
		market.Buy:  {4305, s1Bar(0, 4300.3, 4300.4, 4299.8, 4300.0)},
	}
	for dir, c := range cases {
		for _, required := range []bool{true, false} {
			cfg := &Config{CandleConfirmationOptional: !required}
			conf, reason := s1View(cfg, dir, c.base, c.bare).confirm(instance{}, 4299, 4301, 4299, 4301)
			switch {
			case required && (conf != nil || reason != refusedNoRejection):
				t.Fatalf("%s: require_confirmation: true must refuse a bare touch as %s, got %+v %q", dir, refusedNoRejection, conf, reason)
			case !required && (conf == nil || conf.Type != ""):
				t.Fatalf("%s: require_confirmation: false keeps the bare touch: %+v %q", dir, conf, reason)
			}
		}
	}
}

func s1Decision(tf market.Timeframe, low, high float64) *decision {
	return &decision{inst: instance{Timeframe: tf, Low: low, High: high}}
}

func TestANestedLowerFrameGapIsTheSameThesis(t *testing.T) {
	h1, m15, m5 := s1Decision(market.H1, 4300, 4310), s1Decision(market.M15, 4302, 4306), s1Decision(market.M5, 4303, 4305)
	for _, found := range [][]*decision{{h1, m15, m5}, {m5, m15, h1}} {
		nested := nestedDecisions(found, 0.1)
		for i, d := range found {
			if want := d.inst.Timeframe == market.M5; nested[i] != want {
				t.Fatalf("%s nested=%v, want %v", d.inst.Timeframe, nested[i], want)
			}
		}
	}
	for name, got := range map[string][]bool{
		"a different gap":       nestedDecisions([]*decision{s1Decision(market.H1, 4300, 4310), s1Decision(market.M5, 4320, 4323)}, 0.1),
		"a gap only partly in":  nestedDecisions([]*decision{s1Decision(market.H1, 4300, 4310), s1Decision(market.M5, 4308, 4313)}, 0.1),
		"two gaps of one frame": nestedDecisions([]*decision{s1Decision(market.M15, 4300, 4310), s1Decision(market.M15, 4302, 4306)}, 0.1),
	} {
		if got[0] || got[1] {
			t.Fatalf("%s is never a duplicate: %v", name, got)
		}
	}
}
