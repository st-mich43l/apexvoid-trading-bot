package replaycapture_test

import (
	"sync"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
)

// PR-MATH1 replaced every fixed pip threshold of these strategies with max(k x ATR, m x spread), where k is measured on market noise (docs/research/math1/report.md).
// The real-bar fixtures in testdata were chosen for the MECHANISM they exercise (a widened band, a mirrored market, a rollback, a counted refusal), and each one was
// written against the thresholds below, so the mechanism tests replay with them: the old pip number written as a spread term (spread_pips 1 x multiple = the old pips) and
// the old ATR multiple. How the shipped, measured thresholds move the candidates is the before/after replay of the PR (docs/research/math1/replay.md), not these tests.
type legacyKey struct {
	name      string
	atr, pips float64
}

var legacyThresholds = map[string][]legacyKey{
	"confluence_zone": {{"minimum_overlap", 0.05, 1}, {"minimum_sweep", 0.05, 1}},
	"ifvg":            {{"minimum_gap", 0.5, 2}, {"minimum_break", 0.05, 1}, {"role_flip_fail", 0.3, 2}, {"retest_touch", 0.15, 1}, {"entry_tolerance", 0.15, 1}},
	"crt":             {{"minimum_sweep", 0.1, 2}, {"minimum_reclaim", 0.05, 1}, {"confirmation_buffer", 0, 0}},
	"break_retest":    {{"level_cluster", 0.4, 2}, {"break_buffer", 0.05, 1}, {"break_fail", 0.3, 2}, {"retest_touch", 0.15, 1}, {"entry_tolerance", 0.15, 1}},
	"round_number": {{"minimum_sweep", 0, 5}, {"maximum_sweep", 0, 40}, {"minimum_reclaim", 0, 2}, {"break_buffer", 0, 10}, {"retest_tolerance", 0, 5},
		{"stop_buffer", 0.1, 5}},
	"asia_range":      {{"minimum_sweep", 0.1, 3}, {"minimum_reclaim", 0.05, 1}, {"stop_buffer", 0.1, 5}},
	"shock_retest":    {{"stop_buffer", 0.1, 5}},
	"range_scalp":     {{"entry_width", 0, 3}},
	"impulse_retrace": {{"entry_width", 0, 3}},
}

// legacyEntryCap are the strategies whose entry slice was the instrument's fixed price width (price_scale.fvg_entry_max_width_price).
var legacyEntryCap = map[string]bool{"confluence_zone": true, "supply": true, "demand": true, "order_block": true, "fvg": true, "ifvg": true, "crt": true}

type instrumentScale struct{ pip, entryCap float64 }

var (
	scaleMu    sync.Mutex
	scaleCache = map[string]instrumentScale{}
)

func scaleOf(t *testing.T, symbol string) instrumentScale {
	t.Helper()
	scaleMu.Lock()
	defer scaleMu.Unlock()
	if s, ok := scaleCache[symbol]; ok {
		return s
	}
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	settings, err := engine.LoadSettings(doc, market.M5, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := engine.ApplyInstrument(&settings, doc, symbol); err != nil {
		t.Fatal(err)
	}
	s := instrumentScale{pip: settings.Geometry.PipSize, entryCap: settings.TechniqueZones.Technique.FVGEntryMaxWidthPrice}
	scaleCache[symbol] = s
	return s
}

// legacyParams are the pre-PR-MATH1 thresholds of one strategy on one instrument as parameters of the new formulas.
func legacyParams(t *testing.T, symbol, id string) map[string]any {
	t.Helper()
	out := map[string]any{}
	keys := legacyThresholds[id]
	for _, k := range keys {
		atr := k.atr
		if atr <= 0 && k.pips > 0 {
			atr = 1e-9 // the spread term alone
		}
		out[k.name+"_atr"] = atr
		out[k.name+"_spread_multiple"] = k.pips
	}
	if len(keys) > 0 {
		out["spread_pips"] = 1.0
	}
	if legacyEntryCap[id] {
		s := scaleOf(t, symbol)
		out["entry_max_width_atr"] = 1e-9
		out["entry_max_width_spread_multiple"] = s.entryCap / s.pip
		out["spread_pips"] = 1.0
	}
	if id == "htf_swing" {
		out["spread_pips"] = 3.0
	}
	return out
}

// mechanismParams is the strategy's old thresholds with the caller's overrides on top.
func mechanismParams(t *testing.T, capture *replaycapture.Capture, id string, params map[string]any) map[string]any {
	t.Helper()
	out := legacyParams(t, string(capture.Symbol), id)
	// These tests pin the mechanism of the zone strategies, not the setup-selection rules of PR-SEL2: those are off here, and tested in the strategy packages.
	switch id {
	case "supply", "demand":
		out["require_location"] = false
	case "order_block":
		out["require_location"], out["minimum_departure_atr"] = false, 0.0
	case "fvg":
		out["require_location"], out["refuse_against_h1_trend"] = false, false
	}
	for k, v := range params {
		out[k] = v
	}
	return out
}
