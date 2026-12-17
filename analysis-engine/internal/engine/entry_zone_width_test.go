package engine

import (
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

func widthCandidate(strategy opportunity.StrategyID, low, high float64) opportunity.Candidate {
	return opportunity.Candidate{Strategy: strategy, Entry: opportunity.EntryZone{Low: low, High: high}}
}

// XAU: pip_size 0.1, so 30 pips is 3.00 price units (checked against the instrument's own pip, never assumed).
func TestEntryZoneMinimumWidthXAU(t *testing.T) {
	xau := market.Geometry{Symbol: "XAU", PipSize: 0.1, PriceDigits: 2}
	cases := []struct {
		name     string
		low, hi  float64
		refused  bool
		strategy opportunity.StrategyID
	}{
		{"10 pips refused", 4300.00, 4301.00, true, "supply"},
		{"20 pips refused", 4300.00, 4302.00, true, "demand"},
		{"29.9 pips refused", 4300.00, 4302.99, true, "order_block"},
		{"30 pips accepted", 4300.00, 4303.00, false, "supply"},
		{"40 pips accepted", 4300.00, 4304.00, false, "fvg"},
		{"50 pips accepted", 4300.00, 4305.00, false, "key_level"},
		{"a level band of 3 pips is refused (Break and Retest)", 4115.14, 4115.44, true, "break_retest"},
		// A scalp may enter at one price: its own declared kind exempts it, nothing is reclassified.
		{"scalp 3 pips exempt", 4300.00, 4300.30, false, "range_scalp"},
		{"impulse pullback scalp exempt", 4300.00, 4300.30, false, "impulse_pullback"},
		{"impulse retrace scalp exempt", 4300.00, 4300.30, false, "impulse_retrace"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := EntryZoneBelowMinimumWidth(widthCandidate(tc.strategy, tc.low, tc.hi), xau, 30); got != tc.refused {
				t.Fatalf("refused=%v, want %v", got, tc.refused)
			}
		})
	}
}

// FX has no minimum configured: its single-price entry behaviour is untouched.
func TestEntryZoneMinimumWidthFXUnchanged(t *testing.T) {
	eur := market.Geometry{Symbol: "EURUSD", PipSize: 0.0001, PriceDigits: 5}
	if EntryZoneBelowMinimumWidth(widthCandidate("supply", 1.10000, 1.10005), eur, 0) {
		t.Fatal("an instrument with no minimum must never refuse a zone")
	}
}

// The minimum is a pip count of the instrument: the same 3.00-wide zone is 300 pips of EURUSD-sized pips and must not be mistaken for 30.
func TestEntryZoneMinimumWidthUsesInstrumentPip(t *testing.T) {
	odd := market.Geometry{Symbol: "XAU", PipSize: 0.01, PriceDigits: 2}
	if !EntryZoneBelowMinimumWidth(widthCandidate("supply", 4300, 4302.5), odd, 300) {
		t.Fatal("2.50 price units is 250 pips of a 0.01 pip: below 300")
	}
	if EntryZoneBelowMinimumWidth(widthCandidate("supply", 4300, 4303), odd, 300) {
		t.Fatal("3.00 price units is 300 pips of a 0.01 pip")
	}
}

// The production configuration: XAU carries the 30-pip minimum and its pip is 0.10 (so 30 pips is 3.00 price units); FX carries none.
func TestProductionConfigEntryZoneMinimum(t *testing.T) {
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Skipf("production config not reachable from this checkout: %v", err)
	}
	want := map[string]float64{"XAU": 30, "EURUSD": 0, "GBPUSD": 0, "GBPJPY": 0, "USDJPY": 0}
	for symbol, minimum := range want {
		settings, err := LoadSettings(doc, market.M5, false)
		if err != nil {
			t.Fatal(err)
		}
		if err := ApplyInstrument(&settings, doc, symbol); err != nil {
			t.Fatalf("%s: %v", symbol, err)
		}
		if settings.InstrumentEntryZoneMinimumWidthPips != minimum {
			t.Fatalf("%s: minimum entry zone %v pips, want %v", symbol, settings.InstrumentEntryZoneMinimumWidthPips, minimum)
		}
		if symbol == "XAU" {
			if got := minimum * settings.Geometry.PipSize; got < 2.999999 || got > 3.000001 {
				t.Fatalf("XAU: 30 pips is %v price units, want 3.00", got)
			}
			// PR-SL60: the PR-E1 band cut is gone for XAU (the Algo Bot recalculates the entry instead), and the detectors are given no cap to cut to.
			if settings.InstrumentDeepEntryMinimumWidthPips != 0 {
				t.Fatalf("XAU: no stop-budget band cut since PR-SL60, got %v", settings.InstrumentDeepEntryMinimumWidthPips)
			}
			if !settings.InstrumentStopWideAllowed {
				t.Fatalf("XAU: stop_envelope.refuse_wide is false since PR-SL60")
			}
		} else if settings.InstrumentStopWideAllowed {
			t.Fatalf("%s: only the standard XAU lane lets a wide structure through", symbol)
		}
	}
}

// TL-LIVE-2: only an opportunity that DECLARES the typed single-price execution, from the one approved strategy, is exempt from the entry-zone minimum.
func TestSinglePriceTrendlineIsTheOnlyExemptionFromTheMinimumWidth(t *testing.T) {
	xau := market.Geometry{Symbol: "XAU", PipSize: 0.1, PriceDigits: 2}
	declared := &opportunity.SinglePriceExecution{Price: 4300.15, Timeframe: market.M5, ProjectedAt: 1, ValidUntil: 2}
	corridor := func(strategy opportunity.StrategyID, x *opportunity.SinglePriceExecution) opportunity.Candidate {
		c := widthCandidate(strategy, 4299.60, 4300.40) // an 8-pip corridor
		c.Execution = x
		return c
	}
	cases := []struct {
		name    string
		c       opportunity.Candidate
		refused bool
	}{
		{"Trendline declaring single price: exempt", corridor("trendline", declared), false},
		{"Trendline without the declaration keeps the 30-pip minimum", corridor("trendline", nil), true},
		{"another strategy declaring it is not exempt by declaring it", corridor("key_level", declared), true},
		{"supply declaring it is not exempt", corridor("supply", declared), true},
		{"break and retest without it is refused", corridor("break_retest", nil), true},
		{"Trendline single price on an 8-pip corridor is not a scalp, yet is not refused", corridor("trendline", declared), false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := EntryZoneBelowMinimumWidth(tc.c, xau, 30); got != tc.refused {
				t.Fatalf("refused=%v, want %v", got, tc.refused)
			}
		})
	}
	// The exemption concerns the entry-zone width and nothing else: Trendline is still not classified as a scalp (it keeps the intraday stop envelope).
	if strategyStopEnvelope["trendline"] == stopEnvelopeM1Scalp {
		t.Fatal("Trendline must not be a scalp")
	}
}
