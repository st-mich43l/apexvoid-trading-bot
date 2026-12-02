package orderblock

import (
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// S1: order block publishes only on a confirmed reaction; a block nested in its own qualifying block on a longer frame is the same thesis.

func s1View(cfg *Config, dir market.Direction, base float64, after ...market.Candle) *view {
	var bars []market.Candle
	for i := 0; i < 10; i++ {
		bars = append(bars, market.Candle{Time: int64(1_800_000_000 + i*300), Open: base, High: base + 0.5, Low: base - 0.5, Close: base})
	}
	bars = append(bars, after...)
	cfg.ReactionLookbackBars, cfg.EngulfingMinimumRangeATR = 3, 0.5
	return &view{frame: &analysiscontext.LegacyFrame{Bars: bars, ATR: make([]float64, len(bars))}, cfg: cfg, dir: dir, price: bars[len(bars)-1].Close, atr: 1.5}
}

func s1Bar(i int, open, high, low, close float64) market.Candle {
	return market.Candle{Time: int64(1_800_000_000 + (10+i)*300), Open: open, High: high, Low: low, Close: close}
}

// The same band 4299-4301 for a SELL block (price below it) and a BUY block (price above it), touched by a bar that closes inside with no rejecting shape.
func TestABareTouchPublishesOnlyWhenConfirmationIsOptional(t *testing.T) {
	cases := map[market.Direction]struct {
		base            float64
		bare, rejection market.Candle
	}{
		market.Sell: {4295, s1Bar(0, 4299.7, 4300.2, 4299.6, 4300.0), s1Bar(0, 4300.4, 4301.5, 4299.8, 4299.9)},
		market.Buy:  {4305, s1Bar(0, 4300.3, 4300.4, 4299.8, 4300.0), s1Bar(0, 4299.6, 4300.2, 4298.5, 4300.1)},
	}
	for dir, c := range cases {
		for _, required := range []bool{true, false} {
			cfg := &Config{CandleConfirmationOptional: !required}
			conf := s1View(cfg, dir, c.base, c.bare).reactionFrom(4299, 4301, nil, 0)
			switch {
			case required && conf != nil:
				t.Fatalf("%s: require_confirmation: true must never publish a bare touch, got %+v", dir, conf)
			case !required && (conf == nil || conf.Type != ""):
				t.Fatalf("%s: require_confirmation: false keeps the bare touch: %+v", dir, conf)
			}
			if confirmed := s1View(cfg, dir, c.base, c.rejection).reactionFrom(4299, 4301, nil, 0); confirmed == nil || confirmed.Type == "" {
				t.Fatalf("%s require=%v: a rejecting bar confirms whatever the switch says: %+v", dir, required, confirmed)
			}
		}
	}
}

func s1Decision(tf market.Timeframe, low, high float64) *decision {
	return &decision{inst: instance{Timeframe: tf, Low: low, High: high}}
}

func TestANestedLowerFrameBlockIsTheSameThesis(t *testing.T) {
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
		"a different block":       nestedDecisions([]*decision{s1Decision(market.H1, 4300, 4310), s1Decision(market.M5, 4320, 4323)}, 0.1),
		"a block only partly in":  nestedDecisions([]*decision{s1Decision(market.H1, 4300, 4310), s1Decision(market.M5, 4308, 4313)}, 0.1),
		"two blocks of one frame": nestedDecisions([]*decision{s1Decision(market.M15, 4300, 4310), s1Decision(market.M15, 4302, 4306)}, 0.1),
	} {
		if got[0] || got[1] {
			t.Fatalf("%s is never a duplicate: %v", name, got)
		}
	}
}
