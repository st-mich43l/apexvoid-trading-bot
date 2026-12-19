package supply

import (
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/confluence"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Config is the supply strategy's own parsed configuration (analysis.strategies.supply): every value the strategy reads and nothing it does not.
// Missing keys fail startup. The engine injects only the instrument scale (pip_size, spread_pips, the stop cap) and the shared confluence rubric.
type Config struct {
	// StructureTimeframes are the frames a zone is found on. M5 only confirms and executes.
	StructureTimeframes []market.Timeframe

	// The zone: the range of the candles before a downward departure, a leg of at least DisplacementATRMult x ATR whose bodies are mostly at least
	// MomentumBodyFraction of their range.
	DisplacementATRMult  float64
	MomentumBodyFraction float64
	// MaximumZoneTouches is how many touches a zone may have taken and still be tradable. Under publish_on: confirmation 0 means no limit; under publish_on: tap it
	// means none: only the first return trades.
	MaximumZoneTouches int
	// MaximumZoneATR is the widest zone, in ATR of its frame, that is a zone and not a region.
	MaximumZoneATR float64
	// A wide zone is clipped to its proximal slice of max(EntryMaxWidthATR x the structure frame's ATR, EntryMaxWidthSpreadMultiple x spread) (PR-MATH1: a formula on
	// measured noise, not the instrument's fixed price width). SpreadPips is the instrument's calibrated spread (injected per instrument).
	EntryMaxWidthATR            float64
	EntryMaxWidthSpreadMultiple float64
	SpreadPips                  float64
	MaximumEntryATR             float64

	// Confirmation (M5): the five reaction patterns within ReactionLookbackBars of a touch.
	ReactionLookbackBars int
	// CandleConfirmationOptional is analysis.require_candle_confirmation: false: a touch of the band with no confirming candle is enough for a decision. The zero value
	// is the existing behaviour.
	CandleConfirmationOptional bool
	// RequireConfirmation is the strategy's own require_confirmation (default: the global analysis.require_candle_confirmation). CandleConfirmationOptional is its negation.
	RequireConfirmation      bool
	EngulfingMinimumRangeATR float64

	// Stop and room.
	InvalidationBufferATR float64
	MinimumTargetR        float64
	FallbackTargetR       float64
	ObstaclePivotBars     int

	// Qualification.
	ConfluenceFloor     int
	FibonacciEnabled    bool
	FibonacciEpsilonATR float64
	Confluence          confluence.Config
	ExpiryHours         float64
	PipSize             float64
	// RoundStep is the instrument's round-number spacing (instrument scale, injected): a round number inside a zone is evidence.
	RoundStep float64
	// StructurePivotBars is the fractal width of the structure swings the dealing range is built from; PDPositionScore the points a zone in the premium half
	// of that range earns in its zone score (a score input, never a gate).
	StructurePivotBars int
	PDPositionScore    float64

	// BindWithinExecutionWindow drops a structure whose origin precedes the M5 execution window, as the frozen analysis did. Optional, false in production;
	// only the frozen-Python parity replays set it (engine.WithFrozenWindows).
	BindWithinExecutionWindow bool

	// Formation is the zone definition: the swing-anchored model (a classified major swing, its departure and the base it was made in) or the legacy three-candle
	// base, the weakest zone that may publish, and the thresholds (analysis.yml strategies.supply: zone_model, minimum_zone_strength, swing_*, base_*).
	Formation strategyutil.ZoneFormation

	// EntryMinimumWidthPrice is the instrument's narrowest published entry zone for a non-scalp setup in price units (entry_zone_minimum_width_pips x the pip; 0 = none).
	// The entry planner never offers a price whose band would be narrower.
	EntryMinimumWidthPrice float64

	// PublishOn is "confirmation" (a reaction on the execution frame, the default) or "tap" (PR-SD1: the first return to the proximal edge; tap.go). The four
	// require keys below are conditions of a tap; RoomRiskPips is the stop distance its room is measured in where the instrument holds structure to no cap (XAU).
	PublishOn                string
	RequireDepartureBreak    bool
	RequireHTFLocation       bool
	RequireHTFTrendOrNesting bool
	M5RequiresParent         bool
	RoomRiskPips             float64

	// StopBudget is the instrument's stop envelope (strategyutil.StopBudget); the zero value is no budget.
	StopBudget strategyutil.StopBudget
	// Barrier is the opposing-barrier policy the quality room is limited with.
	Barrier strategyutil.BarrierPolicy
}

func parseConfig(params map[string]any) (Config, error) {
	var c Config
	var err0 error
	floats := map[string]*float64{
		"displacement_atr_mult": &c.DisplacementATRMult, "momentum_body_fraction": &c.MomentumBodyFraction,
		"maximum_zone_atr": &c.MaximumZoneATR, "entry_max_width_atr": &c.EntryMaxWidthATR, "entry_max_width_spread_multiple": &c.EntryMaxWidthSpreadMultiple, "maximum_entry_atr": &c.MaximumEntryATR,
		"engulfing_minimum_range_atr": &c.EngulfingMinimumRangeATR, "invalidation_buffer_atr": &c.InvalidationBufferATR,
		"minimum_target_r": &c.MinimumTargetR, "fallback_target_r": &c.FallbackTargetR,
		"expiry_hours": &c.ExpiryHours, "pip_size": &c.PipSize, "round_step": &c.RoundStep, "pd_position_score": &c.PDPositionScore, "fibonacci_epsilon_atr": &c.FibonacciEpsilonATR,
		"confluence_star_three_ratio": &c.Confluence.StarThreeRatio, "confluence_star_two_ratio": &c.Confluence.StarTwoRatio,
		"confluence_zone_quality_weight": &c.Confluence.ZoneQualityWeight, "confluence_mad_score_weight": &c.Confluence.MADScoreWeight,
		"fibonacci_confluence_weight": &c.Confluence.FibonacciWeight,
	}
	for key, dst := range floats {
		value, err := strategyutil.Float(params, key)
		if err != nil {
			return Config{}, err
		}
		*dst = value
	}
	ints := map[string]*int{
		"maximum_zone_touches": &c.MaximumZoneTouches, "reaction_lookback_bars": &c.ReactionLookbackBars, "obstacle_pivot_bars": &c.ObstaclePivotBars, "structure_pivot_bars": &c.StructurePivotBars,
		"confluence_floor": &c.ConfluenceFloor,
	}
	for key, dst := range ints {
		value, err := strategyutil.Int(params, key)
		if err != nil {
			return Config{}, err
		}
		*dst = value
	}
	if _, present := params["spread_pips"]; present {
		if c.SpreadPips, err0 = strategyutil.Float(params, "spread_pips"); err0 != nil {
			return Config{}, err0
		}
	}
	version, ok := params["confluence_scoring_version"].(string)
	if !ok || version == "" {
		return Config{}, fmt.Errorf("parameter %q must be a string", "confluence_scoring_version")
	}
	c.Confluence.ScoringVersion = version
	var err error
	if c.FibonacciEnabled, ok = params["fibonacci_enabled"].(bool); !ok {
		return Config{}, fmt.Errorf("parameter %q must be boolean", "fibonacci_enabled")
	}
	// M5, M15 and H1 are structure frames (owner rule 23 Nov 2026: setups are found on M5, M15 and H1; M1 only executes). The shared parser refuses M1 and anything else.
	if c.StructureTimeframes, err = strategyutil.ParseStructureTimeframes(params, []market.Timeframe{market.M5, market.M15, market.H1}); err != nil {
		return Config{}, err
	}
	switch {
	case len(c.StructureTimeframes) == 0:
		return Config{}, fmt.Errorf("structure_timeframes must name at least one timeframe above M5")
	case c.DisplacementATRMult <= 0 || c.MomentumBodyFraction < 0 || c.MomentumBodyFraction > 1 || c.MaximumZoneTouches < 0:
		return Config{}, fmt.Errorf("invalid zone definition parameters")
	case c.MaximumZoneATR <= 0 || c.EntryMaxWidthATR <= 0 || c.EntryMaxWidthSpreadMultiple < 0 || c.SpreadPips < 0 || c.MaximumEntryATR <= 0 || c.PipSize <= 0 || c.RoundStep <= 0 || c.PDPositionScore < 0:
		return Config{}, fmt.Errorf("maximum_zone_atr, entry_max_width_atr, maximum_entry_atr, pip_size and round_step must be > 0")
	case c.ReactionLookbackBars < 1 || c.EngulfingMinimumRangeATR < 0:
		return Config{}, fmt.Errorf("invalid confirmation parameters")
	case c.InvalidationBufferATR <= 0 || c.MinimumTargetR <= 0 || c.FallbackTargetR < c.MinimumTargetR || c.ObstaclePivotBars < 1 || c.StructurePivotBars < 1:
		return Config{}, fmt.Errorf("invalid stop or room parameters (fallback_target_r must be >= minimum_target_r)")
	case c.ConfluenceFloor < 1 || c.FibonacciEpsilonATR < 0 || c.ExpiryHours <= 0:
		return Config{}, fmt.Errorf("invalid qualification parameters")
	}
	if c.Formation, err = strategyutil.ParseZoneFormation(params, c.MaximumZoneATR); err != nil {
		return Config{}, err
	}
	if raw, present := params["bind_within_execution_window"]; present {
		if c.BindWithinExecutionWindow, ok = raw.(bool); !ok {
			return Config{}, fmt.Errorf("parameter %q must be boolean", "bind_within_execution_window")
		}
	}
	if c.Barrier, err = strategyutil.ParseBarrierPolicy(params); err != nil {
		return c, err
	}
	if c.StopBudget, err = strategyutil.ParseStopBudget(params); err != nil {
		return Config{}, err
	}
	if _, present := params["entry_zone_minimum_width_pips"]; present {
		pips, err := strategyutil.Float(params, "entry_zone_minimum_width_pips")
		if err != nil {
			return Config{}, err
		}
		if pips < 0 || c.StopBudget.PipSize <= 0 && pips > 0 {
			return Config{}, fmt.Errorf("entry_zone_minimum_width_pips must be >= 0 and needs execution_pip_size")
		}
		c.EntryMinimumWidthPrice = pips * c.StopBudget.PipSize
	}
	c.PublishOn = publishOnConfirmation
	if raw, present := params["publish_on"]; present {
		if c.PublishOn, ok = raw.(string); !ok || c.PublishOn != publishOnConfirmation && c.PublishOn != publishOnTap {
			return Config{}, fmt.Errorf("parameter %q must be %q or %q", "publish_on", publishOnConfirmation, publishOnTap)
		}
	}
	for key, dst := range map[string]*bool{
		"require_departure_break": &c.RequireDepartureBreak, "require_htf_location": &c.RequireHTFLocation,
		"require_htf_trend_or_nesting": &c.RequireHTFTrendOrNesting, "m5_requires_parent_zone": &c.M5RequiresParent,
	} {
		if raw, present := params[key]; present {
			if *dst, ok = raw.(bool); !ok {
				return Config{}, fmt.Errorf("parameter %q must be boolean", key)
			}
		}
	}
	if _, present := params["room_risk_pips"]; present {
		if c.RoomRiskPips, err0 = strategyutil.Float(params, "room_risk_pips"); err0 != nil {
			return Config{}, err0
		}
		if !(c.RoomRiskPips > 0) {
			return Config{}, fmt.Errorf("room_risk_pips must be > 0 when set")
		}
	}
	// require_confirmation (S1): the strategy's own key overrides the global analysis.require_candle_confirmation. True: a bare touch of the band never publishes.
	if c.RequireConfirmation, err = strategyutil.ParseRequireConfirmation(params, strategyutil.RequireCandleConfirmation(params)); err != nil {
		return Config{}, err
	}
	c.CandleConfirmationOptional = !c.RequireConfirmation
	return c, nil
}
