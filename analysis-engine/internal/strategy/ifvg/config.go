package ifvg

import (
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Config is the iFVG v3 technical contract. Every coefficient is read from the
// strategy's parameters (config/analysis.yml); none has a code default, so a
// missing key fails construction. The defaults are hypotheses validated against
// captures (docs/strategies/ifvg.md), not claimed universal constants.
type Config struct {
	// Volatility and history.
	ATRLength       int
	ATRWindowBars   int
	PivotBars       int // fractal width of the swing highs/lows the target is chosen from
	EpisodeLookback int // inversions older than this many M5 periods are not evaluated

	// The original fair-value gap.
	// PR-MATH1: every distance below is max(<name>_atr x the frame's ATR, <name>_spread_multiple x spread) (strategyutil.NoiseThreshold). The ATR multiples are measured on
	// closed bars (algo-bot/scripts/noise_calibration.py); SpreadPips is the instrument's calibrated spread (injected spread_pips; the engine has no quote).
	MinimumGapATR               float64
	MinimumGapSpreadMultiple    float64
	SpreadPips                  float64
	EntryMaxWidthATR            float64 // the widest slice of the inverted gap that may be entered, in ATR (the v3 per-instrument price cap's replacement)
	EntryMaxWidthSpreadMultiple float64
	MinimumOriginBodyATR        float64
	MinimumOriginBody           float64 // middle candle body / range
	MaximumInversionBars        int     // the gap must invert within this many periods of forming

	// The inversion close.
	MinimumBreakSpreadMultiple   float64
	MinimumBreakATR              float64
	MinInversionBody             float64
	MinInversionCloseStr         float64
	MinInversionDisp             float64
	DisplacementGradeATR         float64
	RoleFlipFailSpreadMultiple   float64
	RoleFlipFailATR              float64
	RetestMaxBars                int
	RetestTouchSpreadMultiple    float64
	RetestTouchATR               float64
	ConfirmationWindow           int
	ConfirmationMaxAge           int
	RejectionCloseStr            float64
	RejectionWickRatio           float64
	RejectionBodyRatio           float64
	MaxRetestsPerInverse         int
	RetestDepartureATR           float64
	EntryToleranceSpreadMultiple float64
	EntryToleranceATR            float64
	MaximumEntryDistATR          float64
	InvalidationBufferATR        float64
	TargetLookbackBars           int
	TargetSwingBars              int
	TargetSwingATR               float64
	MinimumTargetRoomATR         float64
	MinimumRewardRisk            float64
	ExpiryHours                  float64

	// Instrument facts the engine injects.
	PipSize              float64
	ExecutionStopMaxPips float64 // 0 disables the pre-check
	// CandleConfirmationOptional: the first touch of the inverted gap is enough, a rejecting candle is not required. It is the negation of RequireConfirmation.
	CandleConfirmationOptional bool

	// StructureTimeframes (v4) are the frames the gap and its inversion are found on, each judged on its own closed bars and ATR; the retest, its rejection, the stop and
	// the entry are read on M5. [M5] is v3. Window lengths: episode_lookback_bars, maximum_inversion_bars and retest_max_bars count bars of the structure frame,
	// confirmation_window_bars counts M5 bars, confirmation_max_age_bars counts structure-frame bars (converted to time).
	StructureTimeframes []market.Timeframe
	// RequireConfirmation (v4, the strategy's own switch "require_confirmation", overriding the global analysis.require_candle_confirmation): a rejecting M5 candle is
	// required; a bare touch of the inverted gap never publishes.
	RequireConfirmation bool
	// WidenToMinimumZone (v4): an entry band narrower than the instrument's minimum entry zone is widened to it on the distal edge (strategyutil.WidenBandToMinimum),
	// the stop kept beyond the widened band and fitted with StopBudget.Fit (a deeper entry or risk_exceeds_execution_envelope, never a compressed stop). false is v3.
	WidenToMinimumZone bool
	// EntryMinimumWidthPips is the instrument's narrowest published entry zone (injected entry_zone_minimum_width_pips; 0 = none, so nothing is widened).
	EntryMinimumWidthPips float64
	// StopBudget is the instrument stop envelope the widened band is fitted with (inactive without the injected execution_pip_size).
	StopBudget strategyutil.StopBudget
}

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	floats := map[string]*float64{
		"minimum_gap_atr": &c.MinimumGapATR, "minimum_gap_spread_multiple": &c.MinimumGapSpreadMultiple, "spread_pips": &c.SpreadPips,
		"entry_max_width_atr": &c.EntryMaxWidthATR, "entry_max_width_spread_multiple": &c.EntryMaxWidthSpreadMultiple,
		"minimum_origin_body_atr": &c.MinimumOriginBodyATR, "minimum_origin_body_ratio": &c.MinimumOriginBody,
		"minimum_break_spread_multiple": &c.MinimumBreakSpreadMultiple, "minimum_break_atr": &c.MinimumBreakATR,
		"minimum_inversion_body_ratio": &c.MinInversionBody, "minimum_inversion_close_strength": &c.MinInversionCloseStr,
		"minimum_inversion_displacement_atr": &c.MinInversionDisp, "displacement_grade_atr": &c.DisplacementGradeATR,
		"role_flip_fail_spread_multiple": &c.RoleFlipFailSpreadMultiple, "role_flip_fail_atr": &c.RoleFlipFailATR,
		"retest_touch_spread_multiple": &c.RetestTouchSpreadMultiple, "retest_touch_atr": &c.RetestTouchATR,
		"rejection_close_strength": &c.RejectionCloseStr, "rejection_wick_ratio": &c.RejectionWickRatio,
		"rejection_body_ratio": &c.RejectionBodyRatio, "retest_departure_atr": &c.RetestDepartureATR,
		"entry_tolerance_spread_multiple": &c.EntryToleranceSpreadMultiple, "entry_tolerance_atr": &c.EntryToleranceATR,
		"maximum_entry_distance_atr": &c.MaximumEntryDistATR, "invalidation_buffer_atr": &c.InvalidationBufferATR,
		"target_swing_atr": &c.TargetSwingATR, "minimum_target_room_atr": &c.MinimumTargetRoomATR,
		"minimum_reward_risk": &c.MinimumRewardRisk, "expiry_hours": &c.ExpiryHours, "pip_size": &c.PipSize,
	}
	for key, dst := range floats {
		value, err := strategyutil.Float(params, key)
		if err != nil {
			return c, fmt.Errorf("ifvg: %w", err)
		}
		*dst = value
	}
	ints := map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars, "pivot_bars": &c.PivotBars, "episode_lookback_bars": &c.EpisodeLookback,
		"maximum_inversion_bars": &c.MaximumInversionBars, "retest_max_bars": &c.RetestMaxBars,
		"confirmation_window_bars": &c.ConfirmationWindow, "confirmation_max_age_bars": &c.ConfirmationMaxAge,
		"max_retests_per_inversion": &c.MaxRetestsPerInverse, "target_lookback_bars": &c.TargetLookbackBars,
		"target_swing_bars": &c.TargetSwingBars,
	}
	for key, dst := range ints {
		value, err := strategyutil.Int(params, key)
		if err != nil {
			return c, fmt.Errorf("ifvg: %w", err)
		}
		*dst = value
	}
	// The execution stop cap is a per-instrument fact the engine injects; absent
	// disables the pre-check (the Algo Bot still rejects an over-envelope stop).
	if _, present := params["execution_stop_max_pips"]; present {
		v, err := strategyutil.Float(params, "execution_stop_max_pips")
		if err != nil {
			return c, fmt.Errorf("ifvg: %w", err)
		}
		if !(v > 0) {
			return c, fmt.Errorf("ifvg: execution_stop_max_pips must be > 0 when set (omit it to disable the pre-check)")
		}
		c.ExecutionStopMaxPips = v
	}
	// v4. Every key is optional: absent means v3 (structure on M5, the global candle-confirmation switch, no widening).
	var err error
	c.StructureTimeframes = []market.Timeframe{market.M5}
	if _, present := params[strategyutil.StructureTimeframesKey]; present {
		if c.StructureTimeframes, err = strategyutil.ParseStructureTimeframes(params, []market.Timeframe{market.M5, market.M15, market.H1}); err != nil {
			return c, fmt.Errorf("ifvg: %w", err)
		}
	}
	if c.RequireConfirmation, err = strategyutil.ParseRequireConfirmation(params, strategyutil.RequireCandleConfirmation(params)); err != nil {
		return c, fmt.Errorf("ifvg: %w", err)
	}
	c.CandleConfirmationOptional = !c.RequireConfirmation
	if raw, present := params["widen_to_minimum_zone"]; present {
		value, isBool := raw.(bool)
		if !isBool {
			return c, fmt.Errorf("ifvg: parameter %q must be a boolean, got %T", "widen_to_minimum_zone", raw)
		}
		c.WidenToMinimumZone = value
	}
	if _, present := params["entry_zone_minimum_width_pips"]; present {
		v, err := strategyutil.Float(params, "entry_zone_minimum_width_pips")
		if err != nil {
			return c, fmt.Errorf("ifvg: %w", err)
		}
		if !(v > 0) {
			return c, fmt.Errorf("ifvg: entry_zone_minimum_width_pips must be > 0 when set")
		}
		c.EntryMinimumWidthPips = v
	}
	if c.StopBudget, err = strategyutil.ParseStopBudget(params); err != nil {
		return c, fmt.Errorf("ifvg: %w", err)
	}
	return c, c.validate()
}

func (c Config) validate() error {
	for name, v := range map[string]int{
		"atr_length": c.ATRLength, "pivot_bars": c.PivotBars, "episode_lookback_bars": c.EpisodeLookback, "maximum_inversion_bars": c.MaximumInversionBars,
		"retest_max_bars": c.RetestMaxBars, "confirmation_window_bars": c.ConfirmationWindow,
		"max_retests_per_inversion": c.MaxRetestsPerInverse, "target_lookback_bars": c.TargetLookbackBars,
		"target_swing_bars": c.TargetSwingBars,
	} {
		if v < 1 {
			return fmt.Errorf("ifvg: %s must be >= 1", name)
		}
	}
	if c.ATRWindowBars < c.ATRLength+1 {
		return fmt.Errorf("ifvg: atr_window_bars must exceed atr_length")
	}
	if c.ConfirmationMaxAge < 0 {
		return fmt.Errorf("ifvg: confirmation_max_age_bars must be >= 0")
	}
	for name, v := range map[string]float64{
		"minimum_gap_atr": c.MinimumGapATR, "minimum_gap_spread_multiple": c.MinimumGapSpreadMultiple, "minimum_origin_body_atr": c.MinimumOriginBodyATR,
		"minimum_break_spread_multiple": c.MinimumBreakSpreadMultiple, "minimum_break_atr": c.MinimumBreakATR, "minimum_inversion_displacement_atr": c.MinInversionDisp,
		"role_flip_fail_spread_multiple": c.RoleFlipFailSpreadMultiple, "role_flip_fail_atr": c.RoleFlipFailATR, "retest_touch_spread_multiple": c.RetestTouchSpreadMultiple,
		"retest_touch_atr": c.RetestTouchATR, "retest_departure_atr": c.RetestDepartureATR, "entry_tolerance_spread_multiple": c.EntryToleranceSpreadMultiple,
		"spread_pips": c.SpreadPips, "entry_max_width_atr": c.EntryMaxWidthATR, "entry_max_width_spread_multiple": c.EntryMaxWidthSpreadMultiple,
		"entry_tolerance_atr": c.EntryToleranceATR, "invalidation_buffer_atr": c.InvalidationBufferATR, "target_swing_atr": c.TargetSwingATR,
		"minimum_target_room_atr": c.MinimumTargetRoomATR, "minimum_reward_risk": c.MinimumRewardRisk,
		"displacement_grade_atr": c.DisplacementGradeATR,
	} {
		if v < 0 {
			return fmt.Errorf("ifvg: %s must be >= 0", name)
		}
	}
	for name, v := range map[string]float64{
		"minimum_origin_body_ratio": c.MinimumOriginBody, "minimum_inversion_body_ratio": c.MinInversionBody,
		"minimum_inversion_close_strength": c.MinInversionCloseStr, "rejection_close_strength": c.RejectionCloseStr,
		"rejection_wick_ratio": c.RejectionWickRatio, "rejection_body_ratio": c.RejectionBodyRatio,
	} {
		if v < 0 || v > 1 {
			return fmt.Errorf("ifvg: %s must be within [0,1]", name)
		}
	}
	if c.PipSize <= 0 || c.ExpiryHours <= 0 || c.MaximumEntryDistATR <= 0 {
		return fmt.Errorf("ifvg: pip_size, expiry_hours and maximum_entry_distance_atr must be > 0")
	}
	return nil
}

// requiredHistory is how many candles before the evaluated bar the detector reads:
// the episode lookback, the age a gap may have when it inverts, and the ATR and
// target windows behind every decision. Slicing to exactly this makes a decision
// independent of how much older history happens to be loaded.
func (c Config) requiredHistory() int {
	span := c.EpisodeLookback + c.MaximumInversionBars + c.ATRWindowBars
	if v := c.EpisodeLookback + c.TargetLookbackBars + c.TargetSwingBars + c.MaximumInversionBars; v > span {
		span = v
	}
	return span + 6
}
