package strategyutil

import (
	"fmt"
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// ZoneModelSwing and ZoneModelLegacy are the two zone definitions of supply and demand. Swing anchors a zone on a classified major swing and its departure
// (structure.FormSwingZones); legacy is the earlier definition (the range of the three candles before a displacement leg), kept as the explicit rollback: set
// zone_model: legacy and the strategy finds zones as it did before SD-3 (the lifecycle fixes of SD-1 still apply).
const (
	ZoneModelSwing  = "swing"
	ZoneModelLegacy = "legacy"
)

// ZoneFormation is the parsed zone-definition configuration of a supply or demand strategy. The zero value is the legacy model.
type ZoneFormation struct {
	Model string
	// MinimumStrength is the weakest zone that may publish; a weaker one stays context.
	MinimumStrength structure.Strength
	// EntryCandidates selects the SD-5 entry: evaluate candidate prices inside the whole structural zone (entry_model: candidates). entry_model: proximal is the earlier
	// entry (the zone's proximal slice, cut to the stop cap by the stop budget) and is the rollback of the entry alone.
	EntryCandidates bool
	// EntryMaxDepthFraction is the deepest entry, as a share of the structure from its proximal edge (entry_max_depth_fraction, in (0, 1]).
	EntryMaxDepthFraction float64
	Zone                  structure.ZoneConfig
	// M5RelevanceBars (swing_relevance_bars_m5, optional, 0 = absent) replaces swing_relevance_bars for a zone found on M5. The classifier reads only the frame's window
	// (analysis.legacy_read.window_bars: M5 150, M15 250, H1 400 bars), and a swing may be relevant for no longer than that window can still show its left side
	// (swing_external_bars), so the M5 value is the window fit (150 - 20), not a tuned threshold. M15 and H1 never read it.
	M5RelevanceBars int
}

// ZoneFor is the zone configuration for a zone found on tf: the strategy's own, with the relevance horizon of M5 where swing_relevance_bars_m5 is set.
func (f ZoneFormation) ZoneFor(tf market.Timeframe) structure.ZoneConfig {
	z := f.Zone
	if tf == market.M5 && f.M5RelevanceBars > 0 {
		z.Major.RelevanceBars = f.M5RelevanceBars
	}
	return z
}

// Swing reports whether the swing-anchored model is in force.
func (f ZoneFormation) Swing() bool { return f.Model == ZoneModelSwing }

// ParseZoneFormation reads the zone-definition leaves of a supply or demand strategy. maximumZoneATR is the strategy's own maximum_zone_atr (the one width limit).
// Every key is required: a strategy never trades a guessed threshold.
func ParseZoneFormation(params map[string]any, maximumZoneATR float64) (ZoneFormation, error) {
	var f ZoneFormation
	model, ok := params["zone_model"].(string)
	if !ok || (model != ZoneModelSwing && model != ZoneModelLegacy) {
		return f, fmt.Errorf("parameter %q must be %q or %q", "zone_model", ZoneModelSwing, ZoneModelLegacy)
	}
	f.Model = model
	entryModel, ok := params["entry_model"].(string)
	if !ok || (entryModel != "candidates" && entryModel != "proximal") {
		return f, fmt.Errorf("parameter %q must be %q or %q", "entry_model", "candidates", "proximal")
	}
	f.EntryCandidates = entryModel == "candidates"
	strength, ok := params["minimum_zone_strength"].(string)
	if !ok {
		return f, fmt.Errorf("parameter %q must be weak, moderate or strong", "minimum_zone_strength")
	}
	switch strength {
	case "weak":
		f.MinimumStrength = structure.StrengthWeak
	case "moderate":
		f.MinimumStrength = structure.StrengthModerate
	case "strong":
		f.MinimumStrength = structure.StrengthStrong
	default:
		return f, fmt.Errorf("parameter %q must be weak, moderate or strong, got %q", "minimum_zone_strength", strength)
	}
	z := &f.Zone
	z.MaximumZoneATR = maximumZoneATR
	floats := map[string]*float64{
		"swing_major_prominence_atr": &z.Major.MajorProminenceATR, "swing_intermediate_prominence_atr": &z.Major.IntermediateProminenceATR,
		"swing_major_departure_atr": &z.Major.MajorDepartureATR, "swing_intermediate_departure_atr": &z.Major.IntermediateDepartureATR,
		"base_max_candle_atr": &z.BaseMaxCandleATR, "minimum_zone_atr": &z.MinimumZoneATR, "strong_departure_atr": &z.StrongDepartureATR,
	}
	ints := map[string]*int{
		"swing_pivot_left_bars": &z.Major.PivotLeftBars, "swing_pivot_right_bars": &z.Major.PivotRightBars, "swing_departure_bars": &z.Major.DepartureBars,
		"swing_external_bars": &z.Major.ExternalBars, "swing_relevance_bars": &z.Major.RelevanceBars,
		"base_departure_gap_bars": &z.DepartureGapBars, "base_max_candles": &z.BaseMaxCandles,
	}
	depth := 0.0
	floats["entry_max_depth_fraction"] = &depth
	if err := ParseNumbers("zone formation", params, floats, ints); err != nil {
		return f, err
	}
	if !(depth > 0) || depth > 1 {
		return f, fmt.Errorf("parameter %q must be in (0, 1]", "entry_max_depth_fraction")
	}
	f.EntryMaxDepthFraction = depth
	if raw, present := params["swing_relevance_bars_m5"]; present {
		var bars float64
		switch v := raw.(type) {
		case int:
			bars = float64(v)
		case int64:
			bars = float64(v)
		case float64:
			bars = v
		default:
			return f, fmt.Errorf("parameter %q must be a whole number of bars, got %T", "swing_relevance_bars_m5", raw)
		}
		if bars < 1 || bars != math.Trunc(bars) {
			return f, fmt.Errorf("parameter %q must be a whole number of bars >= 1, got %v", "swing_relevance_bars_m5", raw)
		}
		f.M5RelevanceBars = int(bars)
	}
	if err := z.Valid(); err != nil {
		return f, err
	}
	return f, nil
}
