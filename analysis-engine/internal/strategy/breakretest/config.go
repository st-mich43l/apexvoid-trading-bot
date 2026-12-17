package breakretest

import (
	"fmt"
	"math"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Protected-structure models: the structure whose loss means the break thesis
// failed. last_pivot is the most recent confirmed pivot on the pre-break side;
// break_origin is the lowest point of the launch (the bars from the pre-break
// window through the acceptance bar).
const (
	ProtectedLastPivot   = "last_pivot"
	ProtectedBreakOrigin = "break_origin"
)

// Config is the Break & Retest v4 technical contract. Every coefficient is
// read from the strategy's parameters (config/analysis.yml); none has a code
// default, so a missing key fails construction. The defaults are validated
// against captures (docs/strategies/break_retest.md), not claimed universal.
type Config struct {
	// StructureTimeframes are the frames the broken level or trendline, the break and its acceptance and the protected structure are read on (M1 is never one).
	// The retest and its rejection are always read on M5. Every "_bars" parameter that describes the structure (pivots, lookbacks, the ATR window) counts bars of the
	// structure frame; retest_max_bars and confirmation_max_age_bars are counted in structure-frame bars and converted to time; confirmation_window_bars (touch to
	// rejection) counts M5 bars.
	StructureTimeframes []market.Timeframe
	// RequireConfirmation: a confirming M5 rejection is required (the strategy's own switch, overriding the global analysis.require_candle_confirmation).
	RequireConfirmation bool
	// StructureCloseBufferATR is the engine's structure-close rule: a close of the structure's own frame beyond the broken reference's far edge by more than this many
	// ATRs of that frame withdraws the published opportunity.
	StructureCloseBufferATR float64

	// Volatility and history.
	ATRLength     int
	ATRWindowBars int

	// Reference structures.
	PivotBars                  int
	ReferenceLookback          int
	EpisodeLookback            int
	LevelMinTouches            int
	LevelClusterSpreadMultiple float64
	LevelClusterATR            float64
	LevelSpanMultiple          float64
	LineMinSpanBars            int
	LineMinSlopeATR            float64
	LineMaxSlopeATR            float64
	LineWickATR                float64
	LineMaxGapRatio            float64
	PreBreakBars               int

	// Breakout acceptance.
	BreakoutAcceptBars        int
	BreakBufferSpreadMultiple float64
	BreakBufferATR            float64
	MinBreakBodyRatio         float64
	MinBreakCloseStrength     float64
	MinBreakDisplacement      float64
	DisplacementGradeATR      float64
	BreakFailSpreadMultiple   float64
	BreakFailATR              float64

	// Retest.
	RetestMaxBars             int
	RetestTouchSpreadMultiple float64
	RetestTouchATR            float64
	ConfirmationWindowBars    int
	ConfirmationMaxAgeBars    int
	RejectionCloseStrength    float64
	RejectionWickRatio        float64
	RejectionBodyRatio        float64
	// CandleConfirmationOptional (analysis.require_candle_confirmation: false)
	// lets the first retest touch be the entry trigger; the rejection candle is
	// still evaluated and reported (Setup.Rejected) but no longer required.
	CandleConfirmationOptional bool

	// Geometry.
	ProtectedStructure           string
	EntryToleranceSpreadMultiple float64
	EntryToleranceATR            float64
	MaximumEntryDistanceATR      float64
	InvalidationBufferATR        float64
	TargetLookbackBars           int
	TargetSwingBars              int
	TargetSwingATR               float64
	MinimumTargetRoomATR         float64
	MinimumRewardRisk            float64
	ExecutionStopMaxPips         float64 // 0 disables the pre-check
	// WidenToMinimumZone (S4, v5): a retest band narrower than the instrument's minimum entry zone is widened to it on the distal edge (strategyutil.WidenBandToMinimum), the
	// stop kept beyond the protected structure and the widened band, and the result fitted with StopBudget.Fit (a deeper entry, or refused risk_exceeds_execution_envelope,
	// never a compressed stop). false is v4's behaviour exactly. Optional; absent means false.
	WidenToMinimumZone bool
	// EntryMinimumWidthPips is the instrument's narrowest published entry zone (injected entry_zone_minimum_width_pips; 0 = none, so nothing is widened).
	EntryMinimumWidthPips float64
	// StopBudget is the instrument stop envelope the widened band is fitted with; inactive unless the engine injected execution_pip_size.
	StopBudget strategyutil.StopBudget
	// ExecutionStopMinPips is the instrument's execution stop floor, read by the quality room only (execution widens a tighter stop to it); 0 is none.
	ExecutionStopMinPips float64
	// Barrier is the opposing-barrier policy the quality room is limited with.
	Barrier     strategyutil.BarrierPolicy
	ExpiryHours float64
	PipSize     float64
	// SpreadPips is the instrument's calibrated spread (injected spread_pips; the engine has no quote). PR-MATH1: every distance of this strategy is
	// max(<name>_atr x the frame's ATR, <name>_spread_multiple x spread), strategyutil.NoiseThreshold; the ATR multiples are measured on closed bars
	// (algo-bot/scripts/noise_calibration.py).
	SpreadPips float64
}

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	floats := map[string]*float64{
		"level_cluster_spread_multiple": &c.LevelClusterSpreadMultiple, "level_cluster_atr": &c.LevelClusterATR, "level_span_multiple": &c.LevelSpanMultiple,
		"line_min_slope_atr": &c.LineMinSlopeATR, "line_max_slope_atr": &c.LineMaxSlopeATR, "line_wick_atr": &c.LineWickATR,
		"line_max_gap_ratio":           &c.LineMaxGapRatio,
		"break_buffer_spread_multiple": &c.BreakBufferSpreadMultiple, "break_buffer_atr": &c.BreakBufferATR,
		"minimum_break_body_ratio": &c.MinBreakBodyRatio, "minimum_break_close_strength": &c.MinBreakCloseStrength,
		"minimum_break_displacement_atr": &c.MinBreakDisplacement, "displacement_grade_atr": &c.DisplacementGradeATR,
		"break_fail_spread_multiple": &c.BreakFailSpreadMultiple, "break_fail_atr": &c.BreakFailATR,
		"retest_touch_spread_multiple": &c.RetestTouchSpreadMultiple, "retest_touch_atr": &c.RetestTouchATR,
		"rejection_close_strength": &c.RejectionCloseStrength, "rejection_wick_ratio": &c.RejectionWickRatio, "rejection_body_ratio": &c.RejectionBodyRatio,
		"entry_tolerance_spread_multiple": &c.EntryToleranceSpreadMultiple, "entry_tolerance_atr": &c.EntryToleranceATR,
		"maximum_entry_distance_atr": &c.MaximumEntryDistanceATR, "invalidation_buffer_atr": &c.InvalidationBufferATR,
		"target_swing_atr": &c.TargetSwingATR, "minimum_target_room_atr": &c.MinimumTargetRoomATR, "minimum_reward_risk": &c.MinimumRewardRisk,
		"expiry_hours": &c.ExpiryHours, "pip_size": &c.PipSize, "spread_pips": &c.SpreadPips,
	}
	for key, dst := range floats {
		value, err := strategyutil.Float(params, key)
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		*dst = value
	}
	ints := map[string]*int{
		"atr_length": &c.ATRLength, "atr_window_bars": &c.ATRWindowBars, "pivot_bars": &c.PivotBars,
		"reference_lookback_bars": &c.ReferenceLookback, "episode_lookback_bars": &c.EpisodeLookback,
		"level_min_touches": &c.LevelMinTouches, "line_min_span_bars": &c.LineMinSpanBars, "pre_break_bars": &c.PreBreakBars,
		"breakout_accept_bars": &c.BreakoutAcceptBars, "retest_max_bars": &c.RetestMaxBars,
		"confirmation_window_bars": &c.ConfirmationWindowBars, "confirmation_max_age_bars": &c.ConfirmationMaxAgeBars,
		"target_lookback_bars": &c.TargetLookbackBars, "target_swing_bars": &c.TargetSwingBars,
	}
	for key, dst := range ints {
		value, err := strategyutil.Int(params, key)
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		*dst = value
	}
	var tfErr error
	if c.StructureTimeframes, tfErr = strategyutil.ParseStructureTimeframes(params, []market.Timeframe{market.M5, market.M15, market.H1}); tfErr != nil {
		return c, fmt.Errorf("break_retest: %w", tfErr)
	}
	var confErr error
	if c.RequireConfirmation, confErr = strategyutil.ParseRequireConfirmation(params, strategyutil.RequireCandleConfirmation(params)); confErr != nil {
		return c, fmt.Errorf("break_retest: %w", confErr)
	}
	c.CandleConfirmationOptional = !c.RequireConfirmation
	closeBuffer, closeErr := strategyutil.Float(params, "structure_close_buffer_atr")
	if closeErr != nil {
		return c, fmt.Errorf("break_retest: %w", closeErr)
	}
	if closeBuffer < 0 || math.IsNaN(closeBuffer) || math.IsInf(closeBuffer, 0) {
		return c, fmt.Errorf("break_retest: structure_close_buffer_atr must be a finite number >= 0")
	}
	c.StructureCloseBufferATR = closeBuffer
	var ok bool
	if c.ProtectedStructure, ok = params["protected_structure"].(string); !ok {
		return c, fmt.Errorf("break_retest: parameter %q must be a string", "protected_structure")
	}
	// The execution stop cap is a per-instrument fact the engine injects; an
	// absent value disables the pre-check (the Algo Bot still rejects an
	// over-envelope stop at execution).
	if _, present := params["execution_stop_max_pips"]; present {
		v, err := strategyutil.Float(params, "execution_stop_max_pips")
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		if !(v > 0) {
			return c, fmt.Errorf("break_retest: execution_stop_max_pips must be > 0 when set (omit it to disable the pre-check)")
		}
		c.ExecutionStopMaxPips = v
	}
	if _, present := params["execution_stop_min_pips"]; present {
		v, err := strategyutil.Float(params, "execution_stop_min_pips")
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		if !(v > 0) {
			return c, fmt.Errorf("break_retest: execution_stop_min_pips must be > 0 when set")
		}
		c.ExecutionStopMinPips = v
	}
	if raw, present := params["widen_to_minimum_zone"]; present {
		value, isBool := raw.(bool)
		if !isBool {
			return c, fmt.Errorf("break_retest: parameter %q must be a boolean, got %T", "widen_to_minimum_zone", raw)
		}
		c.WidenToMinimumZone = value
	}
	if _, present := params["entry_zone_minimum_width_pips"]; present {
		v, err := strategyutil.Float(params, "entry_zone_minimum_width_pips")
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		if !(v > 0) || math.IsInf(v, 0) {
			return c, fmt.Errorf("break_retest: entry_zone_minimum_width_pips must be > 0 when set")
		}
		c.EntryMinimumWidthPips = v
	}
	// The stop budget needs the pip size it measures in (execution_pip_size, injected with the instrument envelope); without it the strategy keeps the pre-check above.
	if _, present := params["execution_pip_size"]; present {
		budget, err := strategyutil.ParseStopBudget(params)
		if err != nil {
			return c, fmt.Errorf("break_retest: %w", err)
		}
		c.StopBudget = budget
	}
	var err error
	if c.Barrier, err = strategyutil.ParseBarrierPolicy(params); err != nil {
		return c, fmt.Errorf("break_retest: %w", err)
	}
	return c, c.validate()
}

func (c Config) validate() error {
	positiveInts := map[string]int{
		"atr_length": c.ATRLength, "pivot_bars": c.PivotBars, "reference_lookback_bars": c.ReferenceLookback,
		"episode_lookback_bars": c.EpisodeLookback, "level_min_touches": c.LevelMinTouches, "line_min_span_bars": c.LineMinSpanBars,
		"pre_break_bars": c.PreBreakBars, "breakout_accept_bars": c.BreakoutAcceptBars, "retest_max_bars": c.RetestMaxBars,
		"confirmation_window_bars": c.ConfirmationWindowBars, "target_lookback_bars": c.TargetLookbackBars, "target_swing_bars": c.TargetSwingBars,
	}
	for name, v := range positiveInts {
		if v < 1 {
			return fmt.Errorf("break_retest: %s must be >= 1", name)
		}
	}
	if c.LevelMinTouches < 2 {
		return fmt.Errorf("break_retest: level_min_touches must be >= 2: a level needs at least two touches")
	}
	if c.ATRWindowBars < c.ATRLength+1 {
		return fmt.Errorf("break_retest: atr_window_bars must exceed atr_length")
	}
	if c.ConfirmationMaxAgeBars < 0 {
		return fmt.Errorf("break_retest: confirmation_max_age_bars must be >= 0")
	}
	nonNegative := map[string]float64{
		"level_cluster_spread_multiple": c.LevelClusterSpreadMultiple, "level_cluster_atr": c.LevelClusterATR, "line_min_slope_atr": c.LineMinSlopeATR,
		"line_wick_atr": c.LineWickATR, "break_buffer_spread_multiple": c.BreakBufferSpreadMultiple, "break_buffer_atr": c.BreakBufferATR,
		"minimum_break_displacement_atr": c.MinBreakDisplacement, "break_fail_spread_multiple": c.BreakFailSpreadMultiple, "break_fail_atr": c.BreakFailATR,
		"retest_touch_spread_multiple": c.RetestTouchSpreadMultiple, "retest_touch_atr": c.RetestTouchATR, "entry_tolerance_spread_multiple": c.EntryToleranceSpreadMultiple,
		"entry_tolerance_atr": c.EntryToleranceATR, "invalidation_buffer_atr": c.InvalidationBufferATR, "target_swing_atr": c.TargetSwingATR,
		"minimum_target_room_atr": c.MinimumTargetRoomATR, "minimum_reward_risk": c.MinimumRewardRisk, "execution_stop_max_pips": c.ExecutionStopMaxPips,
	}
	for name, v := range nonNegative {
		if v < 0 {
			return fmt.Errorf("break_retest: %s must be >= 0", name)
		}
	}
	for name, v := range map[string]float64{
		"minimum_break_body_ratio": c.MinBreakBodyRatio, "minimum_break_close_strength": c.MinBreakCloseStrength,
		"rejection_close_strength": c.RejectionCloseStrength, "rejection_wick_ratio": c.RejectionWickRatio,
		"rejection_body_ratio": c.RejectionBodyRatio,
	} {
		if v < 0 || v > 1 {
			return fmt.Errorf("break_retest: %s must be within [0,1]", name)
		}
	}
	if c.PipSize <= 0 || c.ExpiryHours <= 0 || c.LevelSpanMultiple < 1 || c.LineMaxSlopeATR <= c.LineMinSlopeATR || c.LineMaxGapRatio < 1 || c.MaximumEntryDistanceATR <= 0 {
		return fmt.Errorf("break_retest: invalid parameters")
	}
	switch c.ProtectedStructure {
	case ProtectedLastPivot, ProtectedBreakOrigin:
	default:
		return fmt.Errorf("break_retest: protected_structure %q must be %s or %s", c.ProtectedStructure, ProtectedLastPivot, ProtectedBreakOrigin)
	}
	return nil
}

// requiredHistory is how many candles before the evaluated bar the detector
// reads. Slicing to exactly this makes a decision independent of how much older
// history happens to be loaded.
func (c Config) requiredHistory() int {
	span := c.EpisodeLookback + c.ReferenceLookback + c.PivotBars
	if v := c.EpisodeLookback + c.ATRWindowBars; v > span {
		span = v
	}
	if v := c.EpisodeLookback + c.TargetLookbackBars + c.TargetSwingBars + c.PivotBars; v > span {
		span = v
	}
	return span + c.PivotBars + 2
}
