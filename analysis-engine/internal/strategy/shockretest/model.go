package shockretest

import "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"

// Target kinds: the shock extreme is the thesis' objective; when it leaves less than minimum_target_r of room (a short leg against the stop behind the retest) the
// 1.272 extension of the leg is.
const (
	TargetShockExtreme       = "shock_extreme"
	TargetShockExtension1272 = "shock_extension_1272"
)

// Setup is one fully confirmed Shock Retest episode with its technical geometry. Every timestamp is a candle OPEN time in Unix seconds.
type Setup struct {
	Direction market.Direction
	// Frame is the structure frame the shock and its leg were found on (the retest was read on M5).
	Frame market.Timeframe

	// The shock leg: from the first candle's open to the extreme, completed at ShockTime (the last candle that made or extended it).
	OriginTime, ShockTime int64
	Origin, Extreme       float64
	LegATR                float64 // the leg in ATR measured BEFORE the shock
	RetestTime            int64   // the first candle inside the retracement band
	ConfirmedAt           int64
	ConfirmationAge       int

	EntryLow, EntryHigh float64
	// RetracementLow and RetracementHigh are the 50 to 61.8 percent band itself, the structure the setup stands on; they equal the entry band unless it was widened to
	// the instrument minimum (WidenedToMinimum) or cut by a deeper entry (BudgetCode stop_budget_deep_entry).
	RetracementLow, RetracementHigh float64
	WidenedToMinimum                bool
	// BudgetCode is the stop budget evidence of a widened setup (strategyutil.StopBudget*Evidence); empty when the band was not widened.
	BudgetCode   string
	Stop, Target float64
	TargetKind   string // TargetShockExtreme or TargetShockExtension1272
	M5ATR        float64
	// StopBufferPips/StopBufferATR are the resolved stop buffer (PR-MATH1): max(stop_buffer_atr x M5 ATR, stop_buffer_spread_multiple x spread), published as evidence.
	StopBufferPips, StopBufferATR float64
	RiskPips                      float64
	RewardPips                    float64
	TechnicalRR                   float64

	// Measured facts.
	WickRejection bool
	Engulfing     bool
	RejectionWick float64
	Retracement   float64 // how deep the pullback went into the leg, 0 at the extreme and 1 at the origin
	RetestExtreme float64 // the lowest low (BUY) of the retest, from the first entry into the band to the confirmation, the stop's anchor unless it sits above the band's far edge
}

// Rejection records why a real episode did not become a setup.
type Rejection struct {
	Reason    string
	Direction market.Direction
	At        int64
	// Frame is the structure frame the refused episode was read on (empty: M5).
	Frame market.Timeframe
}

// Analysis is the complete outcome of one evaluation.
type Analysis struct {
	EvaluatedAt int64
	Shocks      int
	Setups      []Setup
	Rejections  []Rejection
}

// Rejection reasons.
const (
	ReasonInvalidCandles          = "invalid_candles"
	ReasonInsufficientM5History   = "insufficient_m5_history"
	ReasonNoRetest                = "no_retest"
	ReasonRetestTooDeep           = "retest_too_deep"
	ReasonRetestNotRejected       = "retest_not_rejected"
	ReasonCounterShock            = "counter_shock"
	ReasonInvalidatedAfterConfirm = "invalidated_after_confirmation"
	ReasonPriceThroughEntry       = "price_through_entry"
	ReasonInvalidStopGeometry     = "invalid_stop_geometry"
	ReasonNoTargetRoom            = "no_target_room"
	ReasonTargetAlreadyReached    = "target_already_reached"
	ReasonRiskExceedsEnvelope     = "risk_exceeds_execution_envelope"
	ReasonConfluenceBelowFloor    = "confluence_below_floor"
	ReasonATRUnavailable          = "atr_unavailable"
	ReasonInsufficientFrame       = "insufficient_frame_history"
	// ReasonDuplicateThesis: the same shock and retest found on a lower frame as well as on a higher one; the higher frame publishes.
	ReasonDuplicateThesis = "duplicate_thesis"
)
