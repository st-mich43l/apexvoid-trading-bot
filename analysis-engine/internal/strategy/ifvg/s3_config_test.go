package ifvg_test

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/ifvg"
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
	// These tests pin the detector under the stop cap a standard XAU structure was held to before PR-SL60 (a structural stop wider than 70 pips is refused, a wide band is cut to
	// 30 pips). Production lifts that cap (stop_envelope.refuse_wide: false; sl60_wide_structure_test.go in package engine pins that) and keeps this one as its rollback.
	engine.WithRefusedWideStops(&settings, 30)
	for _, s := range settings.Strategies {
		if s.ID == ifvg.ID {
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
	t.Fatal("ifvg is not configured")
	return nil
}

// The shipped configuration is v5 on XAU: confirmation required, three structure frames, widening to the injected 30-pip minimum with an active stop budget.
func TestShippedIFVGIsVersionFive(t *testing.T) {
	cfg, err := ifvg.ParseConfig(xauParams(t, nil))
	if err != nil {
		t.Fatal(err)
	}
	if ifvg.Version != "v5" || !cfg.RequireConfirmation || cfg.CandleConfirmationOptional || len(cfg.StructureTimeframes) != 3 || !cfg.WidenToMinimumZone ||
		cfg.EntryMinimumWidthPips != 30 || !cfg.StopBudget.Active() || cfg.StopBudget.DeepEntryMinimumWidthPips <= 0 {
		t.Fatalf("%v %+v", ifvg.Version, cfg)
	}
}

// Absent keys are v3: structure on M5, the global confirmation switch (false in the shipped file), no widening.
func TestRollbackKeysRestoreVersionThree(t *testing.T) {
	p := xauParams(t, map[string]any{"require_candle_confirmation": false})
	delete(p, "require_confirmation")
	delete(p, "structure_timeframes")
	delete(p, "widen_to_minimum_zone")
	cfg, err := ifvg.ParseConfig(p)
	if err != nil {
		t.Fatal(err)
	}
	if cfg.RequireConfirmation || !cfg.CandleConfirmationOptional || len(cfg.StructureTimeframes) != 1 || cfg.StructureTimeframes[0] != market.M5 || cfg.WidenToMinimumZone {
		t.Fatalf("%+v", cfg)
	}
	cfg, err = ifvg.ParseConfig(xauParams(t, map[string]any{"require_confirmation": false, "widen_to_minimum_zone": false, "structure_timeframes": []any{"M5"}}))
	if err != nil || cfg.RequireConfirmation || cfg.WidenToMinimumZone || len(cfg.StructureTimeframes) != 1 {
		t.Fatalf("the documented rollback: %v %+v", err, cfg)
	}
}

func TestIFVGV4KeysAreValidated(t *testing.T) {
	for name, o := range map[string]map[string]any{
		"M1":               {"structure_timeframes": []any{"M1"}},
		"H4":               {"structure_timeframes": []any{"M5", "H4"}},
		"empty":            {"structure_timeframes": []any{}},
		"duplicate":        {"structure_timeframes": []any{"M5", "M5"}},
		"confirmation":     {"require_confirmation": "yes"},
		"widen":            {"widen_to_minimum_zone": 1.0},
		"negative minimum": {"entry_zone_minimum_width_pips": -1.0},
	} {
		if _, err := ifvg.ParseConfig(xauParams(t, o)); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
}
