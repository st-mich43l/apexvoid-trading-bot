package strategyutil

import (
	"math"
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/momentum"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

const t0 = int64(1_800_000_000) // divisible by 3600

// h1Bars is n closed H1 bars, the last one opened at last, each spanning [low, high].
func h1Bars(n int, last int64, low, high float64) []market.Candle {
	out := make([]market.Candle, n)
	for i := range out {
		out[i] = market.Candle{Time: last - int64(n-1-i)*3600, Open: low, High: high, Low: low, Close: high}
	}
	return out
}

func TestH1PositionIsTheBandMiddleInTheClosedRangeOfTheLastDay(t *testing.T) {
	at := t0 + 3600
	bars := h1Bars(30, t0, 4200, 4400)
	if p, ok := H1Position(bars, at, 4349, 4351); !ok || math.Abs(p-0.75) > 1e-9 {
		t.Fatalf("band 4349-4351 in 4200-4400: %v %v", p, ok)
	}
	if p, ok := H1Position(bars, at, 4249, 4251); !ok || math.Abs(p-0.25) > 1e-9 {
		t.Fatalf("band 4249-4251: %v %v", p, ok)
	}
}

// Only bars opened in the 24 hours before the decision and closed by it count: a bar still forming and a bar older than a day never move the range.
func TestH1PositionReadsClosedBarsOfTheLastDayOnly(t *testing.T) {
	at := t0 + 3600
	bars := h1Bars(30, t0, 4200, 4400)
	forming := market.Candle{Time: t0 + 3600, Open: 4300, High: 9000, Low: 100, Close: 4300} // opens at the decision: not closed
	old := market.Candle{Time: at - 24*3600 - 3600, Open: 4300, High: 9000, Low: 100, Close: 4300}
	withNoise := append([]market.Candle{old}, bars...)
	withNoise = append(withNoise, forming)
	a, _ := H1Position(bars, at, 4349, 4351)
	b, ok := H1Position(withNoise, at, 4349, 4351)
	if !ok || a != b {
		t.Fatalf("a forming bar or an old bar moved the position: %v vs %v", a, b)
	}
}

func TestH1PositionFailsOpenWithoutARange(t *testing.T) {
	at := t0 + 3600
	if _, ok := H1Position(h1Bars(5, t0, 4200, 4400), at, 4349, 4351); ok {
		t.Fatal("five bars are not a dealing range")
	}
	if _, ok := H1Position(h1Bars(30, t0, 4300, 4300), at, 4300, 4300); ok {
		t.Fatal("a flat range has no position")
	}
	if _, ok := H1Position(nil, at, 4349, 4351); ok {
		t.Fatal("no bars")
	}
}

func TestLocationAgainstIsBuyInPremiumAndSellInDiscount(t *testing.T) {
	for _, c := range []struct {
		dir      market.Direction
		position float64
		against  bool
	}{
		{market.Buy, 0.75, true}, {market.Buy, 0.25, false}, {market.Buy, 0.5, false},
		{market.Sell, 0.25, true}, {market.Sell, 0.75, false}, {market.Sell, 0.5, false},
		{market.Buy, math.NaN(), false}, {market.Sell, math.NaN(), false},
	} {
		if got := LocationAgainst(c.dir, c.position); got != c.against {
			t.Errorf("%s at %v: against = %v, want %v", c.dir, c.position, got, c.against)
		}
	}
}

func h1Context(trend structure.TrendState, state momentum.State, lastOpen int64) *analysiscontext.MarketContext {
	frame := &analysiscontext.TimeframeContext{Candles: h1Bars(30, lastOpen, 4200, 4400)}
	frame.Structure.Major.Trend = trend
	frame.Momentum = momentum.Result{State: state}
	return &analysiscontext.MarketContext{Timeframes: map[market.Timeframe]*analysiscontext.TimeframeContext{market.H1: frame}}
}

func TestH1TrendIsTheEnginesH1Bias(t *testing.T) {
	at := t0 + 3600
	for _, c := range []struct {
		name string
		ctx  *analysiscontext.MarketContext
		want int
	}{
		{"structure up", h1Context(structure.TrendBullish, momentum.Bear, t0), 1}, // a decided structure is never overridden by momentum
		{"structure down", h1Context(structure.TrendBearish, momentum.Bull, t0), -1},
		{"undecided structure falls back to momentum up", h1Context(structure.TrendRange, momentum.Bull, t0), 1},
		{"undecided structure falls back to momentum down", h1Context(structure.TrendRange, momentum.Bear, t0), -1},
		{"nothing decided", h1Context(structure.TrendRange, momentum.Neutral, t0), 0},
		{"stale frame", h1Context(structure.TrendBearish, momentum.Bear, t0-5*3600), 0},
		{"a bar that has not closed", h1Context(structure.TrendBearish, momentum.Bear, t0+3600), 0},
		{"no context", nil, 0},
		{"no H1 frame", &analysiscontext.MarketContext{}, 0},
	} {
		if got := H1Trend(c.ctx, at); got != c.want {
			t.Errorf("%s: trend %d, want %d", c.name, got, c.want)
		}
	}
}

func TestTrendAgainstNeverRefusesNeutral(t *testing.T) {
	for _, c := range []struct {
		dir     market.Direction
		trend   int
		against bool
	}{
		{market.Buy, -1, true}, {market.Buy, 1, false}, {market.Buy, 0, false},
		{market.Sell, 1, true}, {market.Sell, -1, false}, {market.Sell, 0, false},
	} {
		if got := TrendAgainst(c.dir, c.trend); got != c.against {
			t.Errorf("%s with trend %d: %v, want %v", c.dir, c.trend, got, c.against)
		}
	}
}

func m5Run(n int, high, low float64) []market.Candle {
	out := make([]market.Candle, n)
	for i := range out {
		out[i] = market.Candle{Time: t0 + int64(i)*300, Open: 4300, High: high, Low: low, Close: 4300}
	}
	return out
}

func TestDepartureIsTheFurthestHighAboveTheBandInAtrOfTheFrame(t *testing.T) {
	bars := m5Run(40, 4308, 4299)
	bars[10].High = 4312 // the furthest
	touch := t0 + 30*300
	got, ok := DepartureATR(market.Buy, bars, 300, t0, true, touch, 4300, 4302, 2)
	if !ok || math.Abs(got-6) > 1e-9 { // (4312 - 4300) / 2
		t.Fatalf("BUY departure %v %v, want 6", got, ok)
	}
	sell, ok := DepartureATR(market.Sell, bars, 300, t0, true, touch, 4300, 4302, 2)
	if !ok || math.Abs(sell-1.5) > 1e-9 { // (4302 - 4299) / 2
		t.Fatalf("SELL departure %v %v, want 1.5", sell, ok)
	}
}

// A bar at or after the touch bar, and one that has not closed by it, is never read.
func TestDepartureReadsBarsClosedByTheTouchOnly(t *testing.T) {
	bars := m5Run(40, 4308, 4299)
	touch := t0 + 30*300
	bars[30].High, bars[31].High, bars[35].High = 9999, 9999, 9999
	got, ok := DepartureATR(market.Buy, bars, 300, t0, true, touch, 4300, 4302, 2)
	if !ok || math.Abs(got-4) > 1e-9 { // (4308 - 4300) / 2
		t.Fatalf("departure %v %v read the touch bar or a later one", got, ok)
	}
}

func TestDepartureWindowIsTheZoneFormationElseTheNinetySixBarsBeforeTheTouch(t *testing.T) {
	bars := m5Run(200, 4308, 4299)
	bars[2].High = 4400 // before the 96-bar window
	touch := t0 + 150*300
	unknown, ok := DepartureATR(market.Buy, bars, 300, 0, false, touch, 4300, 4302, 1)
	if !ok || math.Abs(unknown-8) > 1e-9 {
		t.Fatalf("without a formation time the window is 96 bars: %v %v", unknown, ok)
	}
	formed, ok := DepartureATR(market.Buy, bars, 300, t0, true, touch, 4300, 4302, 1)
	if !ok || math.Abs(formed-8) > 1e-9 { // still capped at the last 96 closed bars
		t.Fatalf("the window never exceeds 96 bars: %v %v", formed, ok)
	}
	bars[120].High = 4350
	later, _ := DepartureATR(market.Buy, bars, 300, t0+100*300, true, touch, 4300, 4302, 1)
	if math.Abs(later-50) > 1e-9 {
		t.Fatalf("a zone formed at bar 100 sees bar 120: %v", later)
	}
}

func TestDepartureFailsOpenWithoutAnAtrOrBars(t *testing.T) {
	if _, ok := DepartureATR(market.Buy, m5Run(40, 4308, 4299), 300, t0, true, t0+30*300, 4300, 4302, 0); ok {
		t.Fatal("no ATR")
	}
	if _, ok := DepartureATR(market.Buy, nil, 300, t0, true, t0+30*300, 4300, 4302, 2); ok {
		t.Fatal("no bars")
	}
}

func TestSelectionConfigIsOffByDefaultAndStrictAboutItsKeys(t *testing.T) {
	if c, err := ParseSelectionConfig("demand", map[string]any{}, false, false); err != nil || c.Enabled() {
		t.Fatalf("no key must be off: %+v %v", c, err)
	}
	c, err := ParseSelectionConfig("fvg", map[string]any{"require_location": true, "refuse_against_h1_trend": true}, true, false)
	if err != nil || !c.RequireLocation || !c.RefuseAgainstH1Trend || c.MinimumDepartureATR != 0 {
		t.Fatalf("fvg rules: %+v %v", c, err)
	}
	c, err = ParseSelectionConfig("order_block", map[string]any{"minimum_departure_atr": 5.92}, false, true)
	if err != nil || c.MinimumDepartureATR != 5.92 || !c.Enabled() {
		t.Fatalf("order_block rule: %+v %v", c, err)
	}
	for _, bad := range []struct {
		params                 map[string]any
		allowTrend, allowDepth bool
	}{
		{map[string]any{"require_location": "yes"}, true, true},
		{map[string]any{"refuse_against_h1_trend": true}, false, false},
		{map[string]any{"minimum_departure_atr": 1.0}, false, false},
		{map[string]any{"minimum_departure_atr": -1.0}, false, true},
		{map[string]any{"minimum_departure_atr": "x"}, false, true},
	} {
		if _, err := ParseSelectionConfig("x", bad.params, bad.allowTrend, bad.allowDepth); err == nil {
			t.Errorf("%v must be refused", bad.params)
		}
	}
}

func TestReasonIsTheFirstRuleTheFactsBreak(t *testing.T) {
	c := SelectionConfig{RequireLocation: true, RefuseAgainstH1Trend: true, MinimumDepartureATR: 5}
	for _, tc := range []struct {
		name  string
		dir   market.Direction
		facts SelectionFacts
		want  string
	}{
		{"all pass", market.Buy, SelectionFacts{PositionH1: 0.2, H1Trend: 1, DepartureATR: 6}, ""},
		{"location", market.Buy, SelectionFacts{PositionH1: 0.8, H1Trend: -1, DepartureATR: 1}, RefusedLocationAgainst},
		{"trend", market.Buy, SelectionFacts{PositionH1: 0.2, H1Trend: -1, DepartureATR: 1}, RefusedAgainstH1Trend},
		{"departure", market.Buy, SelectionFacts{PositionH1: 0.2, H1Trend: 0, DepartureATR: 4.9}, RefusedDepartureWeak},
		{"unknown facts pass", market.Sell, UnknownFacts(), ""},
	} {
		if got := c.Reason(tc.dir, tc.facts); got != tc.want {
			t.Errorf("%s: %q, want %q", tc.name, got, tc.want)
		}
	}
	if got := (SelectionConfig{}).Reason(market.Buy, SelectionFacts{PositionH1: 0.9, H1Trend: -1, DepartureATR: 0}); got != "" {
		t.Errorf("an unconfigured rule refused: %q", got)
	}
}
