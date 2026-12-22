package strategyutil

// Setup-selection rules (PR-SEL2). Three refusals the owner shipped on technique grounds after the SEL1 study (algo-bot/scripts/sel1_setup_selection.py), each
// a one-line rollback in config/analysis.yml and each computed here on closed bars only, at the decision (the close of the latest closed M5 bar):
//
//	R1 location   the setup's entry band against the H1 dealing range: BUY in premium (above the middle of the range) or SELL in discount is refused (location_against).
//	R2 H1 trend   the setup against the H1 trend (BUY in an H1 downtrend, SELL in an H1 uptrend; neutral passes) is refused (against_h1_trend). Used by fvg.
//	R3 departure  the setup whose zone left too small a distance (in ATR of the structure frame) is refused (departure_weak). Used by order_block.
//
// The definitions are SEL1's: the H1 dealing range is the high and low of the closed H1 bars that opened within the 24 hours before the decision (at least six of
// them), the position is the middle of the entry band in that range; the H1 trend is the engine's own H1 bias (structure, else H1 momentum); the departure is how far
// price travelled away from the band, over the bars since the zone formed (else the 96 bars before the touch), in ATR of the structure frame. A factor that cannot be
// computed from closed bars passes (fail open): the rule never refuses a setup on missing data.
//
// This file only measures and tells; each strategy applies the rule it is configured for, in its own package, as a refusal before publish.

import (
	"fmt"
	"math"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/momentum"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/quality"
)

// The refusal reasons, shared by every strategy that applies the rule (strategy_refused{reason}).
const (
	RefusedLocationAgainst = "location_against"
	RefusedAgainstH1Trend  = "against_h1_trend"
	RefusedDepartureWeak   = "departure_weak"
)

// The setup evidence a strategy publishes when it applies a selection rule: the H1 location, the H1 trend and the departure, whichever it computed.
const (
	MeasurePDPositionH1 = "pd_position_h1" // the middle of the entry band in the H1 dealing range, 0 (the low) to 1 (the high)
	MeasureH1Trend      = "h1_trend"       // +1 H1 uptrend, -1 H1 downtrend, 0 neutral or unknown
	MeasureDepartureATR = "departure_atr"  // the departure of the zone in ATR of its structure frame
)

const (
	h1Seconds             = 3600
	locationWindowSeconds = 24 * 3600
	locationMinimumBars   = 6
	// DepartureLookbackBars is the window of the departure when the zone has no known formation time: the bars before the touch.
	DepartureLookbackBars = 96
	// h1FreshBars: an H1 frame whose last bar closed more than this many H1 bars before the decision is stale and gives no trend.
	h1FreshBars = 2
)

// SelectionConfig is the three optional keys of a strategy's parameters. All zero (the default) is off: the strategy behaves as it did before the rules.
type SelectionConfig struct {
	RequireLocation      bool    // require_location: refuse a setup whose location is against its side
	RefuseAgainstH1Trend bool    // refuse_against_h1_trend: refuse a setup against the H1 trend
	MinimumDepartureATR  float64 // minimum_departure_atr: refuse a setup whose departure is below this many ATR (0 = off)
}

// Enabled reports whether any rule is configured.
func (c SelectionConfig) Enabled() bool {
	return c.RequireLocation || c.RefuseAgainstH1Trend || c.MinimumDepartureATR > 0
}

// ParseSelectionConfig reads the optional rule keys the strategy supports; a key the strategy does not support is refused so that a misplaced rule never
// silently does nothing. allowTrend and allowDeparture say which of the two strategy-specific rules the strategy has (require_location is common to all).
func ParseSelectionConfig(strategy string, params map[string]any, allowTrend, allowDeparture bool) (SelectionConfig, error) {
	var c SelectionConfig
	boolKey := func(key string, dst *bool, allowed bool) error {
		raw, present := params[key]
		if !present {
			return nil
		}
		if !allowed {
			return fmt.Errorf("%s: parameter %q is not a rule of this strategy", strategy, key)
		}
		value, ok := raw.(bool)
		if !ok {
			return fmt.Errorf("%s: parameter %q must be boolean", strategy, key)
		}
		*dst = value
		return nil
	}
	if err := boolKey("require_location", &c.RequireLocation, true); err != nil {
		return SelectionConfig{}, err
	}
	if err := boolKey("refuse_against_h1_trend", &c.RefuseAgainstH1Trend, allowTrend); err != nil {
		return SelectionConfig{}, err
	}
	if _, present := params["minimum_departure_atr"]; present {
		if !allowDeparture {
			return SelectionConfig{}, fmt.Errorf("%s: parameter %q is not a rule of this strategy", strategy, "minimum_departure_atr")
		}
		value, err := Float(params, "minimum_departure_atr")
		if err != nil {
			return SelectionConfig{}, fmt.Errorf("%s: %w", strategy, err)
		}
		if value < 0 || math.IsNaN(value) || math.IsInf(value, 0) {
			return SelectionConfig{}, fmt.Errorf("%s: minimum_departure_atr must be >= 0", strategy)
		}
		c.MinimumDepartureATR = value
	}
	return c, nil
}

// SelectionFacts are the factors one setup was judged on. A fact that could not be computed from closed bars is NaN (position, departure) or 0 (trend).
type SelectionFacts struct {
	PositionH1   float64 // the middle of the entry band in the H1 dealing range; NaN when not computable
	H1Trend      int     // +1 up, -1 down, 0 neutral or unknown
	DepartureATR float64 // NaN when not computable
}

// UnknownFacts is the facts of a setup nothing could be computed for.
func UnknownFacts() SelectionFacts {
	return SelectionFacts{PositionH1: math.NaN(), DepartureATR: math.NaN()}
}

// ObservedClose is the close time of the latest closed bar of a frame whose bars open at Time and last seconds: the decision time every factor is read at.
func ObservedClose(bars []market.Candle, seconds int64) (int64, bool) {
	if len(bars) == 0 || seconds <= 0 {
		return 0, false
	}
	return bars[len(bars)-1].Time + seconds, true
}

// H1Position is the middle of the entry band [low, high] in the dealing range of the closed H1 bars that opened within the 24 hours before at (and closed by it):
// 0 at the range's low, 1 at its high. ok is false with fewer than six such bars or a flat range.
func H1Position(h1 []market.Candle, at int64, low, high float64) (position float64, ok bool) {
	if !(high >= low) || math.IsNaN(low) || math.IsNaN(high) {
		return math.NaN(), false
	}
	count := 0
	lo, hi := math.Inf(1), math.Inf(-1)
	for i := len(h1) - 1; i >= 0; i-- {
		bar := h1[i]
		if bar.Time+h1Seconds > at {
			continue // not closed at the decision
		}
		if bar.Time < at-locationWindowSeconds {
			break
		}
		count++
		lo, hi = math.Min(lo, bar.Low), math.Max(hi, bar.High)
	}
	if count < locationMinimumBars || !(hi > lo) {
		return math.NaN(), false
	}
	return ((low+high)/2 - lo) / (hi - lo), true
}

// LocationAgainst reports whether the position is against the side: a BUY wants discount (position at or below the middle), a SELL wants premium (at or above it).
// An unknown position is never against.
func LocationAgainst(direction market.Direction, position float64) bool {
	if math.IsNaN(position) {
		return false
	}
	if direction == market.Buy {
		return position > 0.5
	}
	return position < 0.5
}

// H1Trend is the H1 trend the engine itself publishes as the H1 higher-timeframe bias (engine.ClosedHigherTimeframeBiases): the H1 structure's bias when it
// is decided, else the H1 momentum; +1 up, -1 down, 0 when neither is decided or the H1 frame is missing or stale (no bar closed in the last two H1 periods
// before at). Read on closed bars only.
func H1Trend(ctx *analysiscontext.MarketContext, at int64) int {
	if ctx == nil {
		return 0
	}
	frame := ctx.Timeframes[market.H1]
	if frame == nil || len(frame.Candles) == 0 {
		return 0
	}
	closeAt := frame.Candles[len(frame.Candles)-1].Time + h1Seconds
	if closeAt > at || at-closeAt > h1FreshBars*h1Seconds {
		return 0
	}
	switch analysiscontext.DeriveBias(frame.Structure).Direction {
	case market.Buy:
		return 1
	case market.Sell:
		return -1
	}
	switch frame.Momentum.State {
	case momentum.Bull:
		return 1
	case momentum.Bear:
		return -1
	}
	return 0
}

// TrendAgainst reports whether the H1 trend is against the side: a BUY in an H1 downtrend, a SELL in an H1 uptrend. Neutral is never against.
func TrendAgainst(direction market.Direction, trend int) bool {
	return direction == market.Buy && trend < 0 || direction == market.Sell && trend > 0
}

// DepartureATR is how far price travelled away from the band [low, high], in ATR of the structure frame, before coming back: the furthest high above the band's
// low (BUY) or low below the band's high (SELL) over the closed bars of the frame that opened at or after formed (the zone's formation, when it is known and
// earlier than the touch), else over the DepartureLookbackBars bars before the touch, and that closed by the touch bar; at most the last DepartureLookbackBars of
// them. ok is false without a frame ATR or without a bar in the window.
func DepartureATR(direction market.Direction, bars []market.Candle, seconds int64, formed int64, formedKnown bool, touch int64, low, high, atr float64) (float64, bool) {
	if !(atr > 0) || seconds <= 0 || len(bars) == 0 {
		return math.NaN(), false
	}
	first := touch - DepartureLookbackBars*seconds
	if formedKnown && formed < touch {
		first = formed
	}
	// the closed bars of the window, oldest first
	end := len(bars)
	for end > 0 && bars[end-1].Time+seconds > touch {
		end--
	}
	start := end
	for start > 0 && bars[start-1].Time >= first {
		start--
	}
	if end-start > DepartureLookbackBars {
		start = end - DepartureLookbackBars
	}
	if start >= end {
		return math.NaN(), false
	}
	extreme := math.Inf(-1)
	if direction == market.Buy {
		for _, b := range bars[start:end] {
			extreme = math.Max(extreme, b.High)
		}
		extreme -= low
	} else {
		lowest := math.Inf(1)
		for _, b := range bars[start:end] {
			lowest = math.Min(lowest, b.Low)
		}
		extreme = high - lowest
	}
	return math.Max(0, extreme) / atr, true
}

// Reason is the first refusal reason the facts earn under the configuration ("" when the setup passes), in the order location, H1 trend, departure.
func (c SelectionConfig) Reason(direction market.Direction, f SelectionFacts) string {
	switch {
	case c.RequireLocation && LocationAgainst(direction, f.PositionH1):
		return RefusedLocationAgainst
	case c.RefuseAgainstH1Trend && TrendAgainst(direction, f.H1Trend):
		return RefusedAgainstH1Trend
	case c.MinimumDepartureATR > 0 && !math.IsNaN(f.DepartureATR) && f.DepartureATR < c.MinimumDepartureATR:
		return RefusedDepartureWeak
	}
	return ""
}

// Measure publishes the facts the rules read as setup evidence (raw measurements, never scored). A fact that could not be computed is left out.
func (f SelectionFacts) Measure(m *quality.Model) {
	m.Measure(MeasurePDPositionH1, f.PositionH1)
	m.Measure(MeasureH1Trend, float64(f.H1Trend))
	m.Measure(MeasureDepartureATR, f.DepartureATR)
}

// FactsInput is everything one setup's factors are read from. Every field is a fact of closed bars.
type FactsInput struct {
	Market    *analysiscontext.MarketContext
	Direction market.Direction
	// ExecutionBars are the closed M5 bars of the evaluation: the last one's close is the decision time.
	ExecutionBars []market.Candle
	// EntryLow and EntryHigh are the published entry band.
	EntryLow, EntryHigh float64
	// The departure's frame: its closed bars, its period ("" is M5), its ATR, when the zone formed (FormedKnown false when it has no formation time) and the open
	// time of the bar that touched it.
	StructureBars      []market.Candle
	StructureTimeframe market.Timeframe
	StructureATR       float64
	Formed             int64
	FormedKnown        bool
	Touch              int64
}

// ComputeFacts reads the three factors of one setup at the close of the latest closed execution bar. A factor that cannot be computed stays unknown.
func ComputeFacts(in FactsInput) SelectionFacts {
	facts := UnknownFacts()
	at, ok := ObservedClose(in.ExecutionBars, executionSeconds)
	if !ok {
		return facts
	}
	if in.Market != nil {
		if h1 := in.Market.Timeframes[market.H1]; h1 != nil {
			if position, ok := H1Position(h1.Candles, at, in.EntryLow, in.EntryHigh); ok {
				facts.PositionH1 = position
			}
		}
		facts.H1Trend = H1Trend(in.Market, at)
	}
	seconds := int64(executionSeconds)
	if minutes, known := in.StructureTimeframe.Minutes(); known && in.StructureTimeframe != "" {
		seconds = int64(minutes) * 60
	}
	if departure, ok := DepartureATR(in.Direction, in.StructureBars, seconds, in.Formed, in.FormedKnown, in.Touch, in.EntryLow, in.EntryHigh, in.StructureATR); ok {
		facts.DepartureATR = departure
	}
	return facts
}

// executionSeconds is the period of the execution frame (M5).
const executionSeconds = 300
