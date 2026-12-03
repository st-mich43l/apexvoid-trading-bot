package confluencezone_test

import (
	"strings"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/confluencezone"
)

// shippedParams are confluence_zone's parameters for one instrument exactly as the engine hands them to the strategy.
func shippedParams(t *testing.T, symbol string, overrides map[string]any) map[string]any {
	t.Helper()
	doc, err := config.ResolveDocument("../../../../config/apexvoid.yml")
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
	for _, s := range settings.Strategies {
		if s.ID == confluencezone.ID {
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
	t.Fatal("confluence_zone is not configured")
	return nil
}

func TestShippedConfigurationIsV5OnThreeFramesAndRequiresConfirmation(t *testing.T) {
	for _, symbol := range []string{"XAU", "EURUSD", "GBPJPY"} {
		cfg, err := confluencezone.ParseConfig(shippedParams(t, symbol, nil))
		if err != nil {
			t.Fatalf("%s: %v", symbol, err)
		}
		if got := cfg.StructureTimeframes; len(got) != 3 || got[0] != market.M5 || got[1] != market.M15 || got[2] != market.H1 {
			t.Fatalf("%s: structure_timeframes %v", symbol, got)
		}
		if !cfg.RequireConfirmation || cfg.CandleConfirmationOptional {
			t.Fatalf("%s: a bare touch must not publish", symbol)
		}
	}
	if confluencezone.Version != "v5" {
		t.Fatal(confluencezone.Version)
	}
}

// The key exists and is honoured both ways, whatever the global analysis.require_candle_confirmation says.
func TestRequireConfirmationIsTheStrategysOwnKeyBothWays(t *testing.T) {
	for _, global := range []bool{false, true} {
		for _, own := range []bool{false, true} {
			cfg, err := confluencezone.ParseConfig(shippedParams(t, "XAU", map[string]any{"require_candle_confirmation": global, "require_confirmation": own}))
			if err != nil {
				t.Fatal(err)
			}
			if cfg.RequireConfirmation != own || cfg.CandleConfirmationOptional == own {
				t.Fatalf("global %v own %v: got require %v optional %v", global, own, cfg.RequireConfirmation, cfg.CandleConfirmationOptional)
			}
		}
	}
	// Absent: the global value decides (the v4 behaviour).
	params := shippedParams(t, "XAU", nil)
	delete(params, "require_confirmation")
	for _, global := range []bool{false, true} {
		params["require_candle_confirmation"] = global
		cfg, err := confluencezone.ParseConfig(params)
		if err != nil {
			t.Fatal(err)
		}
		if cfg.RequireConfirmation != global {
			t.Fatalf("absent key: global %v, got %v", global, cfg.RequireConfirmation)
		}
	}
}

func TestRollbackParametersRestoreV4Reading(t *testing.T) {
	cfg, err := confluencezone.ParseConfig(shippedParams(t, "XAU", map[string]any{"require_confirmation": false, "structure_timeframes": []string{"M5"}}))
	if err != nil {
		t.Fatal(err)
	}
	if len(cfg.StructureTimeframes) != 1 || cfg.StructureTimeframes[0] != market.M5 || !cfg.CandleConfirmationOptional {
		t.Fatalf("rollback config: %+v", cfg.StructureTimeframes)
	}
}

func TestStructureTimeframesRefusesM1AndUnknownFrames(t *testing.T) {
	for _, bad := range []any{[]string{"M1"}, []string{"M5", "M5"}, []string{"H4"}, []string{}, "M5"} {
		_, err := confluencezone.ParseConfig(shippedParams(t, "XAU", map[string]any{"structure_timeframes": bad}))
		if err == nil {
			t.Fatalf("%v must be refused", bad)
		}
		if !strings.Contains(err.Error(), "structure_timeframes") {
			t.Fatalf("%v: the error must name the parameter: %v", bad, err)
		}
	}
}
