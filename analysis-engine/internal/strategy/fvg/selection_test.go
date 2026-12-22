package fvg

import (
	"math"
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// PR-SEL2: the setup-selection rules of FVG are a refusal applied to a decision that would otherwise publish, on closed bars only.

const selT0 = int64(1_800_000_000) // divisible by 3600: the last M5 bar closes on the hour

// selectionMarket is a market whose H1 dealing range (the last 24 h) is 4200-4400, so its middle is 4300, with the given H1 structure trend.
func selectionMarket(trend structure.TrendState) *analysiscontext.MarketContext {
	var h1 []market.Candle
	for i := 0; i < 30; i++ {
		h1 = append(h1, market.Candle{Time: selT0 - int64(29-i)*3600, Open: 4200, High: 4400, Low: 4200, Close: 4400})
	}
	frame := &analysiscontext.TimeframeContext{Candles: h1}
	frame.Structure.Major.Trend = trend
	return &analysiscontext.MarketContext{Timeframes: map[market.Timeframe]*analysiscontext.TimeframeContext{market.H1: frame}}
}

// selectionBars are 60 M5 bars to the decision (the last closes at selT0+3600, the hour the H1 frame last closed), flat at 4290.5 except for one high `peak` and one
// low `trough`.
func selectionBars(peak, trough float64) []market.Candle {
	var bars []market.Candle
	for i := 0; i < 60; i++ {
		bars = append(bars, market.Candle{Time: selT0 + int64(i-48)*300, Open: 4290.5, High: 4290.6, Low: 4290.4, Close: 4290.5})
	}
	bars[10].High, bars[12].Low = peak, trough
	return bars
}

// selectionCase judges one decision on a band [low, high] of the strategy's own side, under the rule(s) configured.
func selectionCase(t *testing.T, cfg strategyutil.SelectionConfig, trend structure.TrendState, low, high float64, bars []market.Candle) (*decision, []string) {
	t.Helper()
	s := &Strategy{cfg: Config{Selection: cfg}}
	frame := &analysiscontext.LegacyFrame{Bars: bars, DetectorATR: 1}
	base := &view{market: selectionMarket(trend), frame: frame}
	in := instance{Low: low, High: high, Timeframe: market.M5, OriginTime: bars[0].Time, Frame: frame}
	d := &decision{inst: in, direction: market.Buy, conf: &confirmation{TouchTime: bars[50].Time}, entryLow: low, entryHigh: high}
	var refused []string
	return s.applySelection(base, in, d, func(reason string) { refused = append(refused, reason) }), refused
}

// An unconfigured strategy is exactly what it was: the decision comes back untouched, no factor is read, no evidence added.
func TestFVGNoRuleConfiguredLeavesTheDecisionUntouched(t *testing.T) {
	d, refused := selectionCase(t, strategyutil.SelectionConfig{}, structure.TrendBearish, 4350, 4351, selectionBars(4310, 4290))
	if d == nil || len(refused) != 0 || d.selection != nil {
		t.Fatalf("unconfigured: %+v refused %v", d, refused)
	}
}

func TestFVGWrongSideOfTheH1RangeIsRefusedAsLocationAgainst(t *testing.T) {
	d, refused := selectionCase(t, strategyutil.SelectionConfig{RequireLocation: true}, structure.TrendRange, 4350, 4351, selectionBars(4310, 4290))
	if d != nil || len(refused) != 1 || refused[0] != strategyutil.RefusedLocationAgainst {
		t.Fatalf("a BUY at %v-%v (premium of 4200-4400) must be refused as location_against: %+v refused %v", 4350, 4351, d, refused)
	}
}

func TestFVGRightSideOfTheH1RangeIsPublishedWithItsEvidence(t *testing.T) {
	d, refused := selectionCase(t, strategyutil.SelectionConfig{RequireLocation: true}, structure.TrendRange, 4250, 4251, selectionBars(4310, 4290))
	if d == nil || len(refused) != 0 {
		t.Fatalf("a BUY in the discount must publish: %+v refused %v", d, refused)
	}
	if got := d.selection.PositionH1; math.Abs(got-0.2525) > 1e-9 {
		t.Fatalf("pd_position_h1 = %v, want 0.2525", got)
	}
	if d.selection.H1Trend != 0 || math.IsNaN(d.selection.DepartureATR) {
		t.Fatalf("h1_trend / departure_atr evidence missing: %+v", *d.selection)
	}
}

// The rule never refuses on missing data: no H1 frame, no position, the setup is judged as before.
func TestFVGWithoutAnH1RangeTheRuleFailsOpen(t *testing.T) {
	s := &Strategy{cfg: Config{Selection: strategyutil.SelectionConfig{RequireLocation: true}}}
	bars := selectionBars(4310, 4290)
	frame := &analysiscontext.LegacyFrame{Bars: bars, DetectorATR: 1}
	base := &view{market: &analysiscontext.MarketContext{}, frame: frame}
	in := instance{Low: 4350, High: 4351, Timeframe: market.M5, OriginTime: bars[0].Time, Frame: frame}
	d := &decision{inst: in, direction: market.Buy, conf: &confirmation{TouchTime: bars[50].Time}, entryLow: 4350, entryHigh: 4351}
	if got := s.applySelection(base, in, d, func(string) { t.Fatal("refused on missing data") }); got == nil {
		t.Fatal("a setup with no H1 range must publish")
	}
}

// The rule judges the decision as it would be published: a setup another gate already refused stays refused and is never counted again.
func TestFVGANilDecisionStaysNil(t *testing.T) {
	s := &Strategy{cfg: Config{Selection: strategyutil.SelectionConfig{RequireLocation: true}}}
	if got := s.applySelection(&view{}, instance{}, nil, func(string) { t.Fatal("counted a refusal for nothing") }); got != nil {
		t.Fatal("nil in, nil out")
	}
}

func TestFVGAgainstTheH1TrendIsRefused(t *testing.T) {
	cfg := strategyutil.SelectionConfig{RefuseAgainstH1Trend: true}
	for _, c := range []struct {
		name  string
		trend structure.TrendState
		dir   market.Direction
		want  string
	}{
		{"BUY in an H1 downtrend", structure.TrendBearish, market.Buy, strategyutil.RefusedAgainstH1Trend},
		{"SELL in an H1 uptrend", structure.TrendBullish, market.Sell, strategyutil.RefusedAgainstH1Trend},
		{"BUY with an H1 uptrend", structure.TrendBullish, market.Buy, ""},
		{"SELL with an H1 downtrend", structure.TrendBearish, market.Sell, ""},
		{"BUY in a neutral H1", structure.TrendRange, market.Buy, ""},
		{"SELL in a neutral H1", structure.TrendRange, market.Sell, ""},
	} {
		s := &Strategy{cfg: Config{Selection: cfg}}
		bars := selectionBars(4310, 4290)
		frame := &analysiscontext.LegacyFrame{Bars: bars, DetectorATR: 1}
		in := instance{Low: 4300, High: 4301, Timeframe: market.M5, OriginTime: bars[0].Time, Frame: frame}
		d := &decision{inst: in, direction: c.dir, conf: &confirmation{TouchTime: bars[50].Time}, entryLow: 4300, entryHigh: 4301}
		var refused []string
		got := s.applySelection(&view{market: selectionMarket(c.trend), frame: frame}, in, d, func(r string) { refused = append(refused, r) })
		switch {
		case c.want == "" && (got == nil || len(refused) != 0):
			t.Errorf("%s: must publish, got %v refused %v", c.name, got, refused)
		case c.want != "" && (got != nil || len(refused) != 1 || refused[0] != c.want):
			t.Errorf("%s: want %s, got %v refused %v", c.name, c.want, got, refused)
		}
	}
}

// The trend rule is its own key: location alone never refuses on the trend.
func TestFVGTheTrendRuleIsSeparateFromTheLocationRule(t *testing.T) {
	d, refused := selectionCase(t, strategyutil.SelectionConfig{RequireLocation: true}, structure.TrendBearish, 4250, 4251, selectionBars(4310, 4290))
	if d == nil || len(refused) != 0 {
		t.Fatalf("location only: %v %v", d, refused)
	}
}
