package engine

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// PR-SL60: a standard XAU setup is published with the structural stop structure gives it. The Algo Bot owns the fixed 60-pip stop and fits the entry; the Analysis Engine
// no longer refuses a wide structure or cuts its band. FX, the scalp lane and HTF swing keep every refusal exactly as before.

func instrumentSettings(t *testing.T, symbol string) Settings {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	settings, err := LoadSettings(doc, market.M5, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := ApplyInstrument(&settings, doc, symbol); err != nil {
		t.Fatalf("%s: %v", symbol, err)
	}
	return settings
}

func parametersOf(t *testing.T, settings Settings, id string) map[string]any {
	t.Helper()
	for _, s := range settings.Strategies {
		if string(s.ID) == id {
			return s.Parameters
		}
	}
	t.Fatalf("strategy %s is not in the resolved list", id)
	return nil
}

// The stop-budget carriers: every strategy that refused a stop wider than the instrument cap and may cut its band to fit it.
var sl60BudgetStrategies = []string{"key_level", "supply", "demand", "order_block", "fvg", "flip_zone", "trendline", "round_number", "asia_range", "shock_retest", "crt", "break_retest", "ifvg", "confluence_zone"}

func TestXAUPublishesAWideStructureAndEURUSDStillRefusesIt(t *testing.T) {
	xau, eur := instrumentSettings(t, "XAU"), instrumentSettings(t, "EURUSD")
	if !xau.InstrumentStopWideAllowed || eur.InstrumentStopWideAllowed {
		t.Fatalf("refuse_wide: XAU lets it through %v, EURUSD %v", xau.InstrumentStopWideAllowed, eur.InstrumentStopWideAllowed)
	}
	for _, id := range sl60BudgetStrategies {
		xp, ep := parametersOf(t, xau, id), parametersOf(t, eur, id)
		if _, capped := xp["execution_stop_max_pips"]; capped {
			t.Errorf("XAU %s still carries a stop cap %v: a wide structure would be refused", id, xp["execution_stop_max_pips"])
		}
		if _, cut := xp["deep_entry_minimum_width_pips"]; cut {
			t.Errorf("XAU %s still carries the PR-E1 band cut", id)
		}
		if got, ok := ep["execution_stop_max_pips"]; ok && got != 20.0 {
			t.Errorf("EURUSD %s cap %v, want its 20-pip envelope", id, got)
		}
	}
}

// The structural stop of 95 pips, measured the way the strategies do it (StopBudget.Apply on the parameters the engine really injects): published on XAU, refused on EURUSD.
func TestARealNinetyFivePipStructuralStopIsPublishedOnXAUAndRefusedOnEURUSD(t *testing.T) {
	xau, eur := instrumentSettings(t, "XAU"), instrumentSettings(t, "EURUSD")
	for _, id := range []string{"key_level", "round_number", "supply", "shock_retest"} {
		xb, err := strategyutil.ParseStopBudget(parametersOf(t, xau, id))
		if err != nil {
			t.Fatalf("%s: %v", id, err)
		}
		code, publish := xb.Apply(4001.5, 4001.5-95*0.1) // 95 pips of a 0.1 pip
		if !publish || code != strategyutil.StopBudgetStructuralEvidence {
			t.Errorf("XAU %s: 95-pip structural stop publish=%v code=%q, want published as structure", id, publish, code)
		}
		eb, err := strategyutil.ParseStopBudget(parametersOf(t, eur, id))
		if err != nil {
			t.Fatalf("EURUSD %s: %v", id, err)
		}
		if _, publish := eb.Apply(1.1000, 1.1000-95*0.0001); publish {
			t.Errorf("EURUSD %s: a 95-pip stop is published, it must still be refused (risk_exceeds_execution_envelope)", id)
		}
	}
}

// The scalp lane and HTF swing are untouched: they never carried the instrument stop cap and still do not.
func TestScalpLaneAndHTFSwingCarryNoStopCapBeforeOrAfter(t *testing.T) {
	xau := instrumentSettings(t, "XAU")
	for _, id := range []string{"range_scalp", "impulse_retrace", "impulse_pullback", "htf_swing"} {
		params := parametersOf(t, xau, id)
		for _, key := range []string{"execution_stop_max_pips", "deep_entry_minimum_width_pips"} {
			if _, present := params[key]; present {
				t.Errorf("%s carries %s", id, key)
			}
		}
	}
}
