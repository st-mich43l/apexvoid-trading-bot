package asiarange

import (
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Config is the Asia Range v1 technical contract. Every coefficient is read from the strategy's parameters (config/analysis.yml); none has a code
// default. pip_size and the stop-budget keys are per-instrument facts the engine injects.
type Config struct {
	ATRLength, ATRWindowBars int

	// CandleConfirmationOptional (analysis.require_candle_confirmation: false) applies to the accepted-break retest kind only: the first retest
	// candle is the trigger. The sweep/reclaim/structure-shift kind is formation and is unchanged.
	CandleConfirmationOptional bool

	// The anchor: the finalized Asia range, qualified by its width in M15 ATR, live for a window from London open.
	MinimumRangeATR, MaximumRangeATR float64
	ActiveWindowHours                float64

	// Setup A: the London raid.
	// PR-MATH1: the sweep depth floor, the reclaim buffer and the stop buffer are each max(k x ATR, spread multiple x spread) (strategyutil.NoiseThreshold). The k
	// (..._atr) are measured on closed bars (algo-bot/scripts/noise_calibration.py); SpreadPips is the instrument's calibrated spread (injected spread_pips).
	MinimumSweepATR, MinimumSweepSpreadMultiple     float64
	MinimumReclaimATR, MinimumReclaimSpreadMultiple float64
	SpreadPips                                      float64
	ReclaimMaxBars                                  int
	StructurePivotBars                              int
	StructureLookbackBars                           int
	MSSMaxBars                                      int
	MinimumMSSBodyRatio                             float64
	MinimumMSSDisplacementATR                       float64
	MinimumMSSCloseStrength                         float64
	ConfirmationMaxAgeBars                          int

	// Setup B: the London acceptance.
	BreakBufferATR       float64 // M15 ATR units
	AcceptanceCloses     int
	RetestMaxBars        int
	DisplacementGradeATR float64 // M15 ATR units

	EntryBandPips float64
	// EntryZoneMinimumWidthPips is the instrument's narrowest published entry zone (injected entry_zone_minimum_width_pips; 0 = none). With EntryBandMinimumCheck
	// (default true) a configured entry_band_pips below it fails the load: the engine would refuse every setup of such a band.
	EntryZoneMinimumWidthPips float64
	EntryBandMinimumCheck     bool
	MinimumWickRatio          float64
	MeasuredMoveFraction      float64
	StopBufferSpreadMultiple  float64
	StopBufferATR             float64
	MinimumTargetR            float64
	ExpiryHours               float64
	SessionMomentumMinATR     float64

	PipSize float64
	Symbols []string
}

// ParseConfig reads the Asia Range parameters; exported so replay and certification tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	err := strategyutil.ParseNumbers("asia_range", params, map[string]*float64{
		"minimum_range_atr": &c.MinimumRangeATR, "maximum_range_atr": &c.MaximumRangeATR, "active_window_hours": &c.ActiveWindowHours,
		"minimum_sweep_spread_multiple": &c.MinimumSweepSpreadMultiple, "minimum_sweep_atr": &c.MinimumSweepATR,
		"minimum_reclaim_spread_multiple": &c.MinimumReclaimSpreadMultiple, "minimum_reclaim_atr": &c.MinimumReclaimATR, "spread_pips": &c.SpreadPips,
		"minimum_mss_body_ratio": &c.MinimumMSSBodyRatio, "minimum_mss_displacement_atr": &c.MinimumMSSDisplacementATR,
		"minimum_mss_close_strength": &c.MinimumMSSCloseStrength,
		"break_buffer_atr":           &c.BreakBufferATR, "displacement_grade_atr": &c.DisplacementGradeATR,
		"entry_band_pips": &c.EntryBandPips, "minimum_wick_ratio": &c.MinimumWickRatio, "measured_move_fraction": &c.MeasuredMoveFraction,
		"stop_buffer_spread_multiple": &c.StopBufferSpreadMultiple, "stop_buffer_atr": &c.StopBufferATR, "minimum_target_r": &c.MinimumTargetR,
		"expiry_hours": &c.ExpiryHours, "session_momentum_minimum_atr": &c.SessionMomentumMinATR, "pip_size": &c.PipSize,
	}, map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars, "reclaim_max_bars": &c.ReclaimMaxBars,
		"structure_pivot_bars": &c.StructurePivotBars, "structure_lookback_bars": &c.StructureLookbackBars, "mss_max_bars": &c.MSSMaxBars,
		"confirmation_max_age_bars": &c.ConfirmationMaxAgeBars, "acceptance_closes": &c.AcceptanceCloses, "retest_max_bars": &c.RetestMaxBars,
	})
	if err != nil {
		return c, err
	}
	if c.Symbols, err = strategyutil.ParseSymbols(params); err != nil {
		return c, fmt.Errorf("asia_range: %w", err)
	}
	c.CandleConfirmationOptional = !strategyutil.RequireCandleConfirmation(params)
	c.EntryBandMinimumCheck = true
	if raw, present := params["entry_band_minimum_check"]; present {
		value, isBool := raw.(bool)
		if !isBool {
			return c, fmt.Errorf("asia_range: parameter %q must be a boolean, got %T", "entry_band_minimum_check", raw)
		}
		c.EntryBandMinimumCheck = value
	}
	if _, present := params["entry_zone_minimum_width_pips"]; present {
		v, err := strategyutil.Float(params, "entry_zone_minimum_width_pips")
		if err != nil {
			return c, fmt.Errorf("asia_range: %w", err)
		}
		if !(v > 0) {
			return c, fmt.Errorf("asia_range: entry_zone_minimum_width_pips must be > 0 when set")
		}
		c.EntryZoneMinimumWidthPips = v
	}
	return c, c.validate()
}

func (c Config) validate() error {
	switch {
	case c.ATRLength < 2 || c.ATRWindowBars < c.ATRLength+1:
		return fmt.Errorf("asia_range: atr_length must be >= 2 and atr_window_bars must exceed it")
	case c.MinimumRangeATR <= 0 || c.MaximumRangeATR <= c.MinimumRangeATR:
		return fmt.Errorf("asia_range: minimum_range_atr must be > 0 and maximum_range_atr above it")
	case c.ActiveWindowHours <= 0 || c.ActiveWindowHours > 12:
		return fmt.Errorf("asia_range: active_window_hours must be in (0, 12]")
	case c.MinimumSweepSpreadMultiple < 0 || c.MinimumSweepATR < 0 || c.SpreadPips < 0 || c.MinimumSweepSpreadMultiple == 0 && c.MinimumSweepATR == 0:
		return fmt.Errorf("asia_range: a sweep needs a positive minimum penetration (minimum_sweep_atr or minimum_sweep_spread_multiple) and a non-negative spread_pips")
	case c.MinimumReclaimSpreadMultiple < 0 || c.MinimumReclaimATR < 0 || c.ReclaimMaxBars < 0 || c.ReclaimMaxBars > 24:
		return fmt.Errorf("asia_range: invalid reclaim thresholds")
	case c.StructurePivotBars < 1 || c.StructurePivotBars > 5 || c.StructureLookbackBars < c.StructurePivotBars+1:
		return fmt.Errorf("asia_range: invalid structure pivot or lookback")
	case c.MSSMaxBars < 0 || c.MSSMaxBars > 48 || c.ConfirmationMaxAgeBars < 0 || c.ConfirmationMaxAgeBars > 12:
		return fmt.Errorf("asia_range: invalid mss_max_bars or confirmation_max_age_bars")
	case c.MinimumMSSBodyRatio < 0 || c.MinimumMSSBodyRatio > 1 || c.MinimumMSSCloseStrength < 0 || c.MinimumMSSCloseStrength > 1 || c.MinimumMSSDisplacementATR < 0:
		return fmt.Errorf("asia_range: invalid MSS quality thresholds")
	case c.BreakBufferATR < 0 || c.AcceptanceCloses < 1 || c.RetestMaxBars < 1 || c.DisplacementGradeATR < 0:
		return fmt.Errorf("asia_range: invalid break thresholds")
	case c.EntryBandPips <= 0 || c.MinimumWickRatio < 0 || c.MinimumWickRatio > 1:
		return fmt.Errorf("asia_range: entry_band_pips must be > 0 and minimum_wick_ratio in [0, 1]")
	case c.EntryBandMinimumCheck && c.EntryZoneMinimumWidthPips > 0 && c.EntryBandPips < c.EntryZoneMinimumWidthPips-1e-9:
		return fmt.Errorf("asia_range: entry_band_pips %v is narrower than the instrument's minimum entry zone %v pips: every setup would be refused by the engine (set entry_band_pips to at least the minimum; entry_band_minimum_check: false only for the documented rollback)", c.EntryBandPips, c.EntryZoneMinimumWidthPips)
	case c.MeasuredMoveFraction <= 0:
		return fmt.Errorf("asia_range: measured_move_fraction must be > 0")
	case c.StopBufferSpreadMultiple < 0 || c.StopBufferATR < 0 || c.StopBufferSpreadMultiple == 0 && c.StopBufferATR == 0:
		return fmt.Errorf("asia_range: a stop needs a positive buffer (stop_buffer_atr or stop_buffer_spread_multiple)")
	case c.MinimumTargetR <= 0 || c.ExpiryHours <= 0 || c.PipSize <= 0 || c.SessionMomentumMinATR < 0:
		return fmt.Errorf("asia_range: minimum_target_r, expiry_hours and pip_size must be > 0")
	}
	return nil
}
