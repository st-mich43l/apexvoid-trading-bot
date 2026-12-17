package shockretest

import (
	"fmt"
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// The retracement band of the shock leg the first pullback is traded in, the depth beyond which the pullback is a reversal, and the extension of the leg
// used as the second choice of target. They are the definition of the thesis (the 50 to 61.8 percent retracement), not tunable coefficients.
const (
	RetracementNear = 0.5
	RetracementFar  = 0.618
	RetracementDead = 0.786
	// ExtensionTarget is the 1.272 extension of the leg: the second choice of target when the shock extreme leaves too little room.
	ExtensionTarget = 1.272
)

// Config is the Shock Retest v2 technical contract. Every coefficient is read from the strategy's parameters (config/analysis.yml); none has a code
// default. pip_size and the stop-budget keys are per-instrument facts the engine injects.
type Config struct {
	ATRLength, ATRWindowBars int

	ShockRangeATR, MinimumShockBodyRatio, ShockLegATR float64
	SettleBars, RetestMaxBars                         int
	MinimumWickRatio                                  float64
	// CandleConfirmationOptional (analysis.require_candle_confirmation: false):
	// the first candle inside the retracement band is the trigger; a wick or
	// engulfing rejection is still measured and reported when present.
	CandleConfirmationOptional bool
	DisplacementGradeATR       float64
	ConfirmationMaxAgeBars     int

	// The stop buffer is max(StopBufferATR x M5 ATR, StopBufferSpreadMultiple x SpreadPips) (PR-MATH1, strategyutil.NoiseThreshold): StopBufferATR is the q90 of the wick
	// that held beyond a swing level (algo-bot/scripts/noise_calibration.py), SpreadPips the instrument's calibrated spread (injected spread_pips; the engine has no quote).
	StopBufferATR, StopBufferSpreadMultiple, SpreadPips float64
	MinimumTargetR                                      float64
	ExpiryHours                                         float64
	SessionMomentumMinATR                               float64

	PipSize float64
	Symbols []string

	// StructureTimeframes (S5, v3) are the frames a shock and its leg are found on, each judged on its own bars and ATR; the retest, its rejection, the stop and the
	// entry are always read on M5. settle_bars and retest_max_bars count bars of the structure frame (converted to time); confirmation_max_age_bars counts M5 bars.
	// Optional: absent means [M5], v2's behaviour. M1 is never one.
	StructureTimeframes []market.Timeframe
	// WidenToMinimumZone (S5, v3): a retracement band narrower than the instrument's minimum entry zone is widened to it on the distal edge
	// (strategyutil.WidenBandToMinimum), the stop kept beyond the retest extreme and the widened band, and the result fitted with StopBudget.Fit. false is v2's behaviour.
	WidenToMinimumZone bool
	// EntryMinimumWidthPips is the instrument's narrowest published entry zone (injected entry_zone_minimum_width_pips; 0 = none, so nothing is widened).
	EntryMinimumWidthPips float64
	// StopBudget is the instrument stop envelope the widened band is fitted with (inactive without the injected execution_pip_size). The strategy points its Refusals
	// at its own counter.
	StopBudget strategyutil.StopBudget
}

// ParseConfig reads the Shock Retest parameters; exported so replay and certification tooling configure exactly what production does.
func ParseConfig(params map[string]any) (Config, error) { return parseConfig(params) }

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	err := strategyutil.ParseNumbers("shock_retest", params, map[string]*float64{
		"shock_range_atr": &c.ShockRangeATR, "minimum_shock_body_ratio": &c.MinimumShockBodyRatio, "shock_leg_atr": &c.ShockLegATR,
		"minimum_wick_ratio": &c.MinimumWickRatio, "displacement_grade_atr": &c.DisplacementGradeATR,
		"stop_buffer_spread_multiple": &c.StopBufferSpreadMultiple, "stop_buffer_atr": &c.StopBufferATR, "spread_pips": &c.SpreadPips, "minimum_target_r": &c.MinimumTargetR,
		"expiry_hours": &c.ExpiryHours, "session_momentum_minimum_atr": &c.SessionMomentumMinATR, "pip_size": &c.PipSize,
	}, map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars, "settle_bars": &c.SettleBars, "retest_max_bars": &c.RetestMaxBars,
		"confirmation_max_age_bars": &c.ConfirmationMaxAgeBars,
	})
	if err != nil {
		return c, err
	}
	if c.Symbols, err = strategyutil.ParseSymbols(params); err != nil {
		return c, fmt.Errorf("shock_retest: %w", err)
	}
	c.CandleConfirmationOptional = !strategyutil.RequireCandleConfirmation(params)
	c.StructureTimeframes = []market.Timeframe{market.M5}
	if _, present := params[strategyutil.StructureTimeframesKey]; present {
		if c.StructureTimeframes, err = strategyutil.ParseStructureTimeframes(params, []market.Timeframe{market.M5, market.M15, market.H1}); err != nil {
			return c, fmt.Errorf("shock_retest: %w", err)
		}
	}
	if raw, present := params["widen_to_minimum_zone"]; present {
		value, isBool := raw.(bool)
		if !isBool {
			return c, fmt.Errorf("shock_retest: parameter %q must be a boolean, got %T", "widen_to_minimum_zone", raw)
		}
		c.WidenToMinimumZone = value
	}
	if _, present := params["entry_zone_minimum_width_pips"]; present {
		v, ferr := strategyutil.Float(params, "entry_zone_minimum_width_pips")
		if ferr != nil {
			return c, fmt.Errorf("shock_retest: %w", ferr)
		}
		if !(v > 0) || math.IsInf(v, 0) {
			return c, fmt.Errorf("shock_retest: entry_zone_minimum_width_pips must be > 0 when set")
		}
		c.EntryMinimumWidthPips = v
	}
	if _, present := params["execution_pip_size"]; present {
		if c.StopBudget, err = strategyutil.ParseStopBudget(params); err != nil {
			return c, fmt.Errorf("shock_retest: %w", err)
		}
	}
	return c, c.validate()
}

func (c Config) validate() error {
	switch {
	case c.ATRLength < 2 || c.ATRWindowBars < c.ATRLength+1:
		return fmt.Errorf("shock_retest: atr_length must be >= 2 and atr_window_bars must exceed it")
	case c.ShockRangeATR <= 0 || c.ShockLegATR <= 0 || c.MinimumShockBodyRatio < 0 || c.MinimumShockBodyRatio > 1:
		return fmt.Errorf("shock_retest: shock thresholds must be positive and the body ratio in [0, 1]")
	case c.SettleBars < 0 || c.SettleBars > 12 || c.RetestMaxBars < 1 || c.RetestMaxBars > 96:
		return fmt.Errorf("shock_retest: settle_bars must be in [0, 12] and retest_max_bars in [1, 96]")
	case c.MinimumWickRatio < 0 || c.MinimumWickRatio > 1 || c.DisplacementGradeATR < 0:
		return fmt.Errorf("shock_retest: minimum_wick_ratio must be in [0, 1]")
	case c.ConfirmationMaxAgeBars < 0 || c.ConfirmationMaxAgeBars > 12:
		return fmt.Errorf("shock_retest: confirmation_max_age_bars must be in [0, 12]")
	case c.StopBufferSpreadMultiple < 0 || c.StopBufferATR < 0 || c.SpreadPips < 0 || c.StopBufferSpreadMultiple == 0 && c.StopBufferATR == 0:
		return fmt.Errorf("shock_retest: a stop needs a positive buffer (stop_buffer_atr or stop_buffer_spread_multiple) and a non-negative spread_pips")
	case c.MinimumTargetR <= 0 || c.ExpiryHours <= 0 || c.PipSize <= 0 || c.SessionMomentumMinATR < 0:
		return fmt.Errorf("shock_retest: minimum_target_r, expiry_hours and pip_size must be > 0")
	}
	return nil
}
