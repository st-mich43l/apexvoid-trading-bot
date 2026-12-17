package htfswing

import (
	"fmt"
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// Config is the htf_swing technical contract. Every coefficient is read from the strategy's parameters (config/analysis.yml strategies.htf_swing); none has a
// code default, so a missing key fails construction instead of trading a guessed value. The thresholds are hypotheses (docs/strategies/htf-swing.md), not tuned.
type Config struct {
	// Symbols scopes the strategy to instruments (XAU first). Empty = every instrument.
	Symbols []string

	ATRLength     int
	ATRWindowBars int

	// ArmDistanceH4ATR: a POI is armed while price is within this many H4 ATRs of its proximal edge.
	ArmDistanceH4ATR float64
	// MaxPOIDistanceD1ATR: a POI further than this many D1 ATRs from price is too far to trade.
	MaxPOIDistanceD1ATR float64
	// TriggerWindowM30Bars: the M30 CHoCH must close within this many M30 bars after the H4 touch.
	TriggerWindowM30Bars int
	// M5ConfirmationWindowBars: the M5 confirmation must come within this many M5 bars after the M5 touch of the M30 zone.
	M5ConfirmationWindowBars int
	// M5RetryAfterMinutes: after an M5 confirmation was published, the next one of the same setup may be published only this many minutes later (the reaction
	// freshness window of the Algo Bot, so a lapsed plan is retried and a live one is never duplicated).
	M5RetryAfterMinutes int

	StopBufferM30ATR float64
	SpreadMultiple   float64
	// SpreadPips is the instrument's calibrated spread (config/instruments.yml price_scale.calibrated_spread_pips, injected by the engine; PR-MATH1): the engine has no live quote.
	SpreadPips   float64
	MaxStopD1ATR float64

	TargetFrontrunM30ATR float64
	MinTP1R              float64
	MinFinalR            float64
	MergeR               float64

	EntryValidHours float64

	// EntryZoneMinimumWidthPips is the instrument's minimum entry zone (injected by the engine from the instrument policy); 0 = none known.
	EntryZoneMinimumWidthPips float64
	ExecutionPipSize          float64

	EngulfingMinimumRangeATR float64

	// Zone is the swing-anchored zone formation read on H4 and M30 (structure.FormSwingZonesDetailed).
	Zone structure.ZoneConfig
}

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	var err error
	if c.Symbols, err = strategyutil.ParseSymbols(params); err != nil {
		return c, fmt.Errorf("htf_swing: %w", err)
	}
	floats := map[string]*float64{
		"arm_distance_h4_atr": &c.ArmDistanceH4ATR, "max_poi_distance_d1_atr": &c.MaxPOIDistanceD1ATR,
		"stop_buffer_m30_atr": &c.StopBufferM30ATR, "spread_multiple": &c.SpreadMultiple, "spread_pips": &c.SpreadPips,
		"max_stop_d1_atr": &c.MaxStopD1ATR, "target_frontrun_m30_atr": &c.TargetFrontrunM30ATR,
		"min_tp1_r": &c.MinTP1R, "min_final_r": &c.MinFinalR, "merge_r": &c.MergeR, "entry_valid_hours": &c.EntryValidHours,
		"engulfing_minimum_range_atr": &c.EngulfingMinimumRangeATR,
	}
	ints := map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars,
		"trigger_window_m30_bars": &c.TriggerWindowM30Bars, "m5_confirmation_window_bars": &c.M5ConfirmationWindowBars,
		"m5_retry_after_minutes": &c.M5RetryAfterMinutes,
	}
	if err := strategyutil.ParseNumbers("htf_swing", params, floats, ints); err != nil {
		return c, err
	}
	// The engine injects the instrument's scale; absent means no instrument minimum applies (replay tools that configure the strategy by hand).
	for key, target := range map[string]*float64{"entry_zone_minimum_width_pips": &c.EntryZoneMinimumWidthPips, "execution_pip_size": &c.ExecutionPipSize} {
		if _, present := params[key]; present {
			v, err := strategyutil.Float(params, key)
			if err != nil {
				return c, fmt.Errorf("htf_swing: %w", err)
			}
			*target = v
		}
	}
	zone, ok := params["zone"].(map[string]any)
	if !ok {
		return c, fmt.Errorf("htf_swing: parameter %q must be a mapping", "zone")
	}
	z := &c.Zone
	zoneFloats := map[string]*float64{
		"swing_major_prominence_atr": &z.Major.MajorProminenceATR, "swing_intermediate_prominence_atr": &z.Major.IntermediateProminenceATR,
		"swing_major_departure_atr": &z.Major.MajorDepartureATR, "swing_intermediate_departure_atr": &z.Major.IntermediateDepartureATR,
		"base_max_candle_atr": &z.BaseMaxCandleATR, "minimum_zone_atr": &z.MinimumZoneATR, "maximum_zone_atr": &z.MaximumZoneATR,
		"strong_departure_atr": &z.StrongDepartureATR,
	}
	zoneInts := map[string]*int{
		"swing_pivot_left_bars": &z.Major.PivotLeftBars, "swing_pivot_right_bars": &z.Major.PivotRightBars, "swing_departure_bars": &z.Major.DepartureBars,
		"swing_external_bars": &z.Major.ExternalBars, "swing_relevance_bars": &z.Major.RelevanceBars,
		"base_departure_gap_bars": &z.DepartureGapBars, "base_max_candles": &z.BaseMaxCandles,
	}
	if err := strategyutil.ParseNumbers("htf_swing.zone", zone, zoneFloats, zoneInts); err != nil {
		return c, err
	}
	if err := z.Valid(); err != nil {
		return c, fmt.Errorf("htf_swing: %w", err)
	}
	return c, c.validate()
}

func (c Config) validate() error {
	positive := map[string]float64{
		"arm_distance_h4_atr": c.ArmDistanceH4ATR, "max_poi_distance_d1_atr": c.MaxPOIDistanceD1ATR, "stop_buffer_m30_atr": c.StopBufferM30ATR,
		"max_stop_d1_atr": c.MaxStopD1ATR, "min_tp1_r": c.MinTP1R, "min_final_r": c.MinFinalR, "entry_valid_hours": c.EntryValidHours,
	}
	for key, v := range positive {
		if !(v > 0) || math.IsInf(v, 0) {
			return fmt.Errorf("htf_swing: %s must be > 0", key)
		}
	}
	nonNegative := map[string]float64{
		"spread_multiple": c.SpreadMultiple, "spread_pips": c.SpreadPips, "target_frontrun_m30_atr": c.TargetFrontrunM30ATR,
		"merge_r": c.MergeR, "engulfing_minimum_range_atr": c.EngulfingMinimumRangeATR,
	}
	for key, v := range nonNegative {
		if v < 0 || math.IsNaN(v) || math.IsInf(v, 0) {
			return fmt.Errorf("htf_swing: %s must be >= 0", key)
		}
	}
	if c.MinFinalR < c.MinTP1R {
		return fmt.Errorf("htf_swing: min_final_r must be >= min_tp1_r")
	}
	if c.ATRLength < 2 || c.ATRWindowBars <= c.ATRLength {
		return fmt.Errorf("htf_swing: atr_length must be >= 2 and atr_window_bars greater than it")
	}
	if c.TriggerWindowM30Bars < 1 || c.M5ConfirmationWindowBars < 1 || c.M5RetryAfterMinutes < 1 {
		return fmt.Errorf("htf_swing: trigger_window_m30_bars, m5_confirmation_window_bars and m5_retry_after_minutes must be >= 1")
	}
	return nil
}

// appliesTo reports whether the strategy runs on symbol (an empty scope is every instrument).
func (c Config) appliesTo(symbol market.Symbol) bool {
	if len(c.Symbols) == 0 {
		return true
	}
	for _, s := range c.Symbols {
		if s == string(symbol) {
			return true
		}
	}
	return false
}

// pip is the pip size distances are reported in (0 = unknown, pip distances are then 0).
func (c Config) pip() float64 { return c.ExecutionPipSize }
