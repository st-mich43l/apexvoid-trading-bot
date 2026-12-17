package shockretest_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/shockretest"
)

// PR-MATH1: the stop buffer is max(stop_buffer_atr x M5 ATR, stop_buffer_spread_multiple x spread), published in pips and in ATR.

func noBudget(p map[string]any) map[string]any {
	delete(p, "execution_pip_size") // the stop envelope is tested on its own below; without it the setup is judged on the buffer alone
	return p
}

func scaled(in series, f float64) series {
	scale := func(c []market.Candle) []market.Candle {
		out := make([]market.Candle, len(c))
		for i, x := range c {
			out[i] = market.Candle{Time: x.Time, Open: x.Open * f, High: x.High * f, Low: x.Low * f, Close: x.Close * f, Volume: x.Volume}
		}
		return out
	}
	out := series{m5: scale(in.m5), frames: map[market.Timeframe][]market.Candle{}}
	for tf, c := range in.frames {
		out.frames[tf] = scale(c)
	}
	return out
}

func TestStopBufferIsTheLargerOfTheAtrAndTheSpreadTerm(t *testing.T) {
	in := load(t)
	cases := []struct {
		name           string
		k, multiple    float64
		spread         float64
		wantATRTerm    bool
		wantSpreadTerm bool
	}{
		{"atr binds", 0.5, 1, 1, true, false},
		{"spread floor binds when the atr term is tiny (k x ATR is a thousandth of a pip)", 0.00001, 4, 1, false, true},
	}
	for _, c := range cases {
		p := noBudget(xauParams(t, map[string]any{"stop_buffer_atr": c.k, "stop_buffer_spread_multiple": c.multiple, "spread_pips": c.spread}))
		s := only(t, detectAt(t, p, in, m5SellAsOf), market.Sell, market.M5, m5SellConfirmed)
		want := math.Max(c.k*s.M5ATR, c.multiple*c.spread*xauPip)
		if math.Abs(s.StopBufferPips*xauPip-want) > 1e-9 {
			t.Fatalf("%s: buffer %.4f price, want max(%.2f x ATR %.3f, %.0f x %.1f pips) = %.4f", c.name, s.StopBufferPips*xauPip, c.k, s.M5ATR, c.multiple, c.spread, want)
		}
		if c.wantATRTerm && math.Abs(s.StopBufferATR-c.k) > 1e-9 || c.wantSpreadTerm && math.Abs(s.StopBufferPips-c.multiple*c.spread) > 1e-9 {
			t.Fatalf("%s: published %v pips / %v ATR", c.name, s.StopBufferPips, s.StopBufferATR)
		}
	}
}

// The same fixture with every price doubled has twice the ATR: the resolved buffer in pips doubles, in ATR it does not move.
func TestStopBufferScalesWithTheAtr(t *testing.T) {
	in := load(t)
	p := func() map[string]any {
		return noBudget(xauParams(t, map[string]any{"stop_buffer_atr": 0.5, "stop_buffer_spread_multiple": 0.0001, "spread_pips": 0.1}))
	}
	a := only(t, detectAt(t, p(), in, m5SellAsOf), market.Sell, market.M5, m5SellConfirmed)
	b := only(t, detectAt(t, p(), scaled(in, 2), m5SellAsOf), market.Sell, market.M5, m5SellConfirmed)
	if math.Abs(b.StopBufferPips/a.StopBufferPips-2) > 1e-6 || math.Abs(b.StopBufferATR-a.StopBufferATR) > 1e-9 {
		t.Fatalf("buffer %.3f -> %.3f pips, %.4f -> %.4f ATR", a.StopBufferPips, b.StopBufferPips, a.StopBufferATR, b.StopBufferATR)
	}
}

// The instrument stop envelope still applies: a calibrated buffer that pushes the stop past the 70-pip XAU cap is refused, never compressed.
func TestEnvelopeStillRefusesAnOversizeStop(t *testing.T) {
	in := load(t)
	ok := xauParams(t, map[string]any{"stop_buffer_atr": 0.10, "stop_buffer_spread_multiple": 5.0})
	if got := detectAt(t, ok, in, m5SellAsOf); len(got.Setups) == 0 {
		t.Fatal("the v3 buffer publishes this setup")
	}
	wide := xauParams(t, map[string]any{"stop_buffer_atr": 8.0, "stop_buffer_spread_multiple": 5.0})
	got := detectAt(t, wide, in, m5SellAsOf)
	for _, s := range got.Setups {
		if s.Frame == market.M5 && s.ConfirmedAt == m5SellConfirmed {
			t.Fatalf("an oversize stop was published: %+v", s)
		}
	}
	refused := false
	for _, r := range got.Rejections {
		refused = refused || r.Reason == shockretest.ReasonRiskExceedsEnvelope
	}
	if !refused {
		t.Fatalf("want %s among the rejections, got %+v", shockretest.ReasonRiskExceedsEnvelope, got.Rejections)
	}
}
