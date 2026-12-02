package asiarange_test

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/asiarange"
)

func xauParams(t *testing.T, overrides map[string]any) map[string]any {
	t.Helper()
	doc, err := config.ResolveDocument("../../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	settings, err := engine.LoadSettings(doc, market.M5, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := engine.ApplyInstrument(&settings, doc, "XAU"); err != nil {
		t.Fatal(err)
	}
	for _, s := range settings.Strategies {
		if s.ID == asiarange.ID {
			p := map[string]any{}
			for k, v := range s.Parameters {
				p[k] = v
			}
			for k, v := range overrides {
				p[k] = v
			}
			return p
		}
	}
	t.Fatal("asia_range is not configured")
	return nil
}

// S5 (v3): the shipped band is the XAU minimum entry zone, and the loader refuses a configured band below the injected instrument minimum.
func TestAsiaRangeBandIsTheMinimumEntryZoneAndTheLoaderChecksIt(t *testing.T) {
	cfg, err := asiarange.ParseConfig(xauParams(t, nil))
	if err != nil {
		t.Fatal(err)
	}
	if cfg.EntryBandPips != 30 || cfg.EntryZoneMinimumWidthPips != 30 || !cfg.EntryBandMinimumCheck {
		t.Fatalf("shipped: band %v minimum %v check %v", cfg.EntryBandPips, cfg.EntryZoneMinimumWidthPips, cfg.EntryBandMinimumCheck)
	}
	if _, err := asiarange.ParseConfig(xauParams(t, map[string]any{"entry_band_pips": 20.0})); err == nil {
		t.Fatal("a 20-pip band below the 30-pip XAU minimum must fail to load")
	}
	if _, err := asiarange.ParseConfig(xauParams(t, map[string]any{"entry_band_pips": 45.0})); err != nil {
		t.Fatalf("a wider band loads: %v", err)
	}
	// The documented rollback: v2's 20 pips with the check off loads.
	cfg, err = asiarange.ParseConfig(xauParams(t, map[string]any{"entry_band_pips": 20.0, "entry_band_minimum_check": false}))
	if err != nil || cfg.EntryBandPips != 20 {
		t.Fatalf("rollback: %v", err)
	}
	if _, err := asiarange.ParseConfig(xauParams(t, map[string]any{"entry_band_minimum_check": "no"})); err == nil {
		t.Fatal("the check switch must be a boolean")
	}
	// No injected minimum (an instrument without one) checks nothing.
	p := xauParams(t, map[string]any{"entry_band_pips": 20.0})
	delete(p, "entry_zone_minimum_width_pips")
	if _, err := asiarange.ParseConfig(p); err != nil {
		t.Fatalf("without a minimum there is nothing to check: %v", err)
	}
}
