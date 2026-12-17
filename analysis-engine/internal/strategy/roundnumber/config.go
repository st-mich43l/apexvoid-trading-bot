package roundnumber

import (
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Config is the Round Number v1 technical contract. Every coefficient is read from the strategy's parameters (config/analysis.yml); none has a code
// default, so a missing key fails construction instead of silently trading a guessed value. pip_size, execution_stop_max_pips (the budget keys) and
// trading_day_rollover_utc_hour are per-instrument facts the engine injects.
type Config struct {
	HandleStep, MajorStep, MaxHandleDistanceATR float64
	ATRLength, ATRWindowBars                    int

	// Setup A: the stop run.
	// PR-MATH1: each of these is max(k x ATR, spread multiple x spread) (strategyutil.NoiseThreshold). The k (..._atr) are measured on closed bars
	// (algo-bot/scripts/noise_calibration.py); SpreadPips is the instrument's calibrated spread (injected spread_pips; the engine has no quote).
	MinimumSweepATR, MinimumSweepSpreadMultiple     float64
	MaximumSweepATR, MaximumSweepSpreadMultiple     float64
	MinimumReclaimATR, MinimumReclaimSpreadMultiple float64
	SpreadPips                                      float64
	ReclaimMaxBars, AcceptanceCloses                int
	ConfirmationMode                                string
	// CandleConfirmationOptional (analysis.require_candle_confirmation: false) applies to the accepted-break retest kind only: the first retest
	// candle is the trigger. The sweep/reclaim/structure-shift kind is formation and is unchanged.
	CandleConfirmationOptional bool
	StructurePivotBars         int
	StructureLookbackBars      int
	MSSMaxBars                 int
	MinimumMSSBodyRatio        float64
	MinimumMSSDisplacementATR  float64
	MinimumMSSCloseStrength    float64
	ConfirmationMaxAgeBars     int

	// Setup B: the accepted break.
	EntryBandPips                                     float64 // the owner's 30-pip XAU minimum entry zone: a definition, not a noise threshold
	BreakBufferATR, BreakBufferSpreadMultiple         float64
	MinimumBreakBodyRatio                             float64
	MinimumBreakRangeATR                              float64
	RetestMaxBars                                     int
	RetestToleranceATR, RetestToleranceSpreadMultiple float64
	DisplacementGradeATR                              float64

	MinimumWickRatio         float64
	StopBufferSpreadMultiple float64
	StopBufferATR            float64
	MinimumTargetR           float64
	ExpiryHours              float64

	SessionMomentumMinimumATR float64
	PipSize                   float64
	TradingDayRolloverHour    int
	Symbols                   []string
}

// ParseConfig reads the Round Number parameters; exported so replay and certification tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	err := strategyutil.ParseNumbers("round_number", params, map[string]*float64{
		"handle_step": &c.HandleStep, "major_step": &c.MajorStep, "max_handle_distance_atr": &c.MaxHandleDistanceATR,
		"minimum_sweep_atr": &c.MinimumSweepATR, "minimum_sweep_spread_multiple": &c.MinimumSweepSpreadMultiple,
		"maximum_sweep_atr": &c.MaximumSweepATR, "maximum_sweep_spread_multiple": &c.MaximumSweepSpreadMultiple,
		"minimum_reclaim_atr": &c.MinimumReclaimATR, "minimum_reclaim_spread_multiple": &c.MinimumReclaimSpreadMultiple, "spread_pips": &c.SpreadPips,
		"minimum_mss_body_ratio": &c.MinimumMSSBodyRatio, "minimum_mss_displacement_atr": &c.MinimumMSSDisplacementATR,
		"minimum_mss_close_strength": &c.MinimumMSSCloseStrength,
		"entry_band_pips":            &c.EntryBandPips, "break_buffer_atr": &c.BreakBufferATR, "break_buffer_spread_multiple": &c.BreakBufferSpreadMultiple, "minimum_break_body_ratio": &c.MinimumBreakBodyRatio,
		"minimum_break_range_atr": &c.MinimumBreakRangeATR, "retest_tolerance_atr": &c.RetestToleranceATR, "retest_tolerance_spread_multiple": &c.RetestToleranceSpreadMultiple, "displacement_grade_atr": &c.DisplacementGradeATR,
		"minimum_wick_ratio": &c.MinimumWickRatio, "stop_buffer_spread_multiple": &c.StopBufferSpreadMultiple, "stop_buffer_atr": &c.StopBufferATR,
		"minimum_target_r": &c.MinimumTargetR, "expiry_hours": &c.ExpiryHours,
		"session_momentum_minimum_atr": &c.SessionMomentumMinimumATR, "pip_size": &c.PipSize,
	}, map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars, "reclaim_max_bars": &c.ReclaimMaxBars, "acceptance_closes": &c.AcceptanceCloses,
		"structure_pivot_bars": &c.StructurePivotBars, "structure_lookback_bars": &c.StructureLookbackBars, "mss_max_bars": &c.MSSMaxBars,
		"confirmation_max_age_bars": &c.ConfirmationMaxAgeBars, "retest_max_bars": &c.RetestMaxBars,
		"trading_day_rollover_utc_hour": &c.TradingDayRolloverHour,
	})
	if err != nil {
		return c, err
	}
	var ok bool
	if c.ConfirmationMode, ok = params["confirmation_mode"].(string); !ok {
		return c, fmt.Errorf("round_number: parameter %q must be a string", "confirmation_mode")
	}
	if c.Symbols, err = strategyutil.ParseSymbols(params); err != nil {
		return c, fmt.Errorf("round_number: %w", err)
	}
	c.CandleConfirmationOptional = !strategyutil.RequireCandleConfirmation(params)
	return c, c.validate()
}

func (c Config) validate() error {
	switch {
	case c.HandleStep <= 0 || c.MajorStep < c.HandleStep:
		return fmt.Errorf("round_number: handle_step must be > 0 and major_step >= handle_step")
	case c.MaxHandleDistanceATR <= 0:
		return fmt.Errorf("round_number: max_handle_distance_atr must be > 0")
	case c.ATRLength < 2 || c.ATRWindowBars < c.ATRLength+1:
		return fmt.Errorf("round_number: atr_length must be >= 2 and atr_window_bars must exceed it")
	case c.MinimumSweepATR < 0 || c.MinimumSweepSpreadMultiple < 0 || c.MinimumSweepATR == 0 && c.MinimumSweepSpreadMultiple == 0 || c.SpreadPips < 0:
		return fmt.Errorf("round_number: a sweep needs a positive minimum penetration (minimum_sweep_atr or minimum_sweep_spread_multiple) and a non-negative spread_pips")
	case c.MaximumSweepATR < c.MinimumSweepATR || c.MaximumSweepSpreadMultiple < c.MinimumSweepSpreadMultiple || c.MaximumSweepATR == 0 && c.MaximumSweepSpreadMultiple == 0:
		return fmt.Errorf("round_number: maximum_sweep_atr and maximum_sweep_spread_multiple must be at least the minimums")
	case c.MinimumReclaimATR < 0 || c.MinimumReclaimSpreadMultiple < 0 || c.ReclaimMaxBars < 0 || c.ReclaimMaxBars > 24 || c.AcceptanceCloses < 1:
		return fmt.Errorf("round_number: invalid reclaim window or acceptance_closes")
	case c.ConfirmationMode != "mss":
		return fmt.Errorf("round_number: confirmation_mode must be %q", "mss")
	case c.StructurePivotBars < 1 || c.StructurePivotBars > 5 || c.StructureLookbackBars < c.StructurePivotBars+1:
		return fmt.Errorf("round_number: invalid structure pivot or lookback")
	case c.MSSMaxBars < 0 || c.MSSMaxBars > 48 || c.ConfirmationMaxAgeBars < 0 || c.ConfirmationMaxAgeBars > 12:
		return fmt.Errorf("round_number: invalid mss_max_bars or confirmation_max_age_bars")
	case c.MinimumMSSBodyRatio < 0 || c.MinimumMSSBodyRatio > 1 || c.MinimumMSSCloseStrength < 0 || c.MinimumMSSCloseStrength > 1 || c.MinimumMSSDisplacementATR < 0:
		return fmt.Errorf("round_number: invalid MSS quality thresholds")
	case c.EntryBandPips <= 0 || c.BreakBufferATR < 0 || c.BreakBufferSpreadMultiple < 0 || c.RetestToleranceATR < 0 || c.RetestToleranceSpreadMultiple < 0:
		return fmt.Errorf("round_number: entry_band_pips must be > 0 and the break buffer and retest tolerance terms >= 0")
	case c.MinimumBreakBodyRatio < 0 || c.MinimumBreakBodyRatio > 1 || c.MinimumBreakRangeATR < 0 || c.DisplacementGradeATR < 0:
		return fmt.Errorf("round_number: invalid break thresholds")
	case c.RetestMaxBars < 1:
		return fmt.Errorf("round_number: retest_max_bars must be >= 1")
	case c.MinimumWickRatio < 0 || c.MinimumWickRatio > 1:
		return fmt.Errorf("round_number: minimum_wick_ratio must be in [0, 1]")
	case c.StopBufferSpreadMultiple < 0 || c.StopBufferATR < 0 || c.StopBufferSpreadMultiple == 0 && c.StopBufferATR == 0:
		return fmt.Errorf("round_number: a stop needs a positive buffer (stop_buffer_atr or stop_buffer_spread_multiple)")
	case c.MinimumTargetR <= 0 || c.ExpiryHours <= 0 || c.PipSize <= 0 || c.SessionMomentumMinimumATR < 0:
		return fmt.Errorf("round_number: minimum_target_r, expiry_hours and pip_size must be > 0")
	case c.TradingDayRolloverHour < 0 || c.TradingDayRolloverHour > 23:
		return fmt.Errorf("round_number: trading_day_rollover_utc_hour must be in [0, 23]")
	}
	return nil
}
