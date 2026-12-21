package supply_test

import (
	"reflect"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/supply"
)

// S1: the shipped configuration, and the rollback that restores the previous behaviour, parsed by the strategy itself.

func shippedParams(t *testing.T) map[string]any {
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
		if string(s.ID) == "supply" {
			params := map[string]any{}
			for k, v := range s.Parameters {
				params[k] = v
			}
			return params
		}
	}
	t.Fatal("supply is not configured")
	return nil
}

func TestShippedOriginsAndM5Confirmation(t *testing.T) {
	required, optional, frames, err := supply.ConfirmationForTest(shippedParams(t))
	if err != nil {
		t.Fatal(err)
	}
	if !required || optional {
		t.Fatalf("require_confirmation: true means a bare touch never publishes: required=%v optional=%v", required, optional)
	}
	if want := []market.Timeframe{market.M15, market.H1}; !reflect.DeepEqual(frames, want) {
		t.Fatalf("structure frames %v, want %v", frames, want)
	}
}

// The documented rollback (require_confirmation: false, structure_timeframes: [M15, H1]) restores the previous behaviour: the bare touch is allowed again and M5
// is no longer a structure frame.
func TestTheRollbackRestoresThePreviousBehaviour(t *testing.T) {
	params := shippedParams(t)
	params["require_confirmation"] = false
	params["structure_timeframes"] = []any{"M15", "H1"}
	required, optional, frames, err := supply.ConfirmationForTest(params)
	if err != nil {
		t.Fatal(err)
	}
	if required || !optional || !reflect.DeepEqual(frames, []market.Timeframe{market.M15, market.H1}) {
		t.Fatalf("rollback: required=%v optional=%v frames=%v", required, optional, frames)
	}
}

// Without its own key the strategy follows the global analysis.require_candle_confirmation (the engine injects it), as before S1.
func TestWithoutItsOwnKeyTheGlobalSwitchDecides(t *testing.T) {
	for _, global := range []bool{true, false} {
		params := shippedParams(t)
		delete(params, "require_confirmation")
		params["require_candle_confirmation"] = global
		required, optional, _, err := supply.ConfirmationForTest(params)
		if err != nil || required != global || optional == global {
			t.Fatalf("global %v: required=%v optional=%v err=%v", global, required, optional, err)
		}
	}
}

func TestM1IsNeverAStructureFrameAndTheKeyMustBeABoolean(t *testing.T) {
	for name, mutate := range map[string]func(map[string]any){
		"missing frames": func(p map[string]any) { delete(p, "structure_timeframes") },
		"M5 listed":      func(p map[string]any) { p["structure_timeframes"] = []any{"M5", "M15"} },
		"M1 listed":      func(p map[string]any) { p["structure_timeframes"] = []any{"M1", "M15"} },
		"an empty list":  func(p map[string]any) { p["structure_timeframes"] = []any{} },
		"a duplicate":    func(p map[string]any) { p["structure_timeframes"] = []any{"M15", "M15"} },
		"a string flag":  func(p map[string]any) { p["require_confirmation"] = "yes" },
		"a numeric flag": func(p map[string]any) { p["require_confirmation"] = 1 },
	} {
		params := shippedParams(t)
		mutate(params)
		if _, _, _, err := supply.ConfirmationForTest(params); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
}
