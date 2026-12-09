package htfswing

import (
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// The typed chain of one setup. Everything here is in the prices of the BUY-oriented view (see view.go); a SELL's prices are negated until they leave through
// view.out. Every timestamp is a candle OPEN time in Unix seconds (the engine's convention); a candle's close is its open plus the frame length.

// d1Read is the daily bias.
type d1Read struct {
	brk           breakEvent
	protected     float64
	protectedTime int64
	rangeLow      float64
	rangeHigh     float64
	pd            float64 // 0 = at the favourable edge of the range (the discount of a BUY, the premium of a SELL), 1 = at the far edge
	atr           float64
	lastClose     float64
	lastBarTime   int64
	layer         structure.StructureLayer
}

// poi is the H4 point of interest.
type poi struct {
	zone       structure.SwingZone
	brk        breakEvent
	originTime int64
	atr        float64
	// touchTime is the open time of the first H4 bar that traded into the zone after it formed (0 = untouched).
	touchTime int64
}

// trigger is the M30 touch and CHoCH.
type trigger struct {
	touchIndex int
	touchTime  int64
	lowIndex   int // the post-touch low
	lowTime    int64
	low        float64
	chochIndex int
	chochTime  int64
	chochClose int64 // the close of the CHoCH bar: the setup is pending from here
	chochLevel float64
	chochBody  float64 // body of the CHoCH bar over the M30 ATR
	legHigh    float64
	swept      bool
	sweptLevel float64
	sweepFrame market.Timeframe
	atr        float64
}

// entryZone is the M30 entry zone, the invalidation and the technical stop.
type entryZone struct {
	low, high    float64 // the entry band; high is the proximal edge (the worst entry: the largest stop distance), low the deep edge
	widened      bool
	invalidation float64
	stop         float64
	stopDistance float64 // proximal (worst) entry to stop, price units
}

// confirmation is the M5 confirmation inside the M30 zone.
type confirmation struct {
	touchIndex   int
	touchTime    int64
	index        int
	time         int64 // open of the confirming bar
	kind         string
	level        float64
	refinedLow   float64
	refinedHigh  float64
	hasRefined   bool
	reactionBody float64
}

// Setup is one fully confirmed htf_swing episode with its technical geometry, in market prices (the SELL view already mapped back).
type Setup struct {
	Direction market.Direction

	// Identity: the H4 point of interest anchor, the side and the M30 CHoCH bar.
	POIAnchorTime  int64
	TriggerTime    int64
	ConfirmedAt    int64 // open time of the M5 confirming bar
	ConfirmedClose int64

	EntryLow, EntryHigh float64
	Stop, Invalidation  float64
	StopPips            float64
	Targets             []Target
	Quality             Quality
}

// Rejection records why a setup in progress did not become (or stay) an executable setup.
type Rejection struct {
	Reason    string
	Direction market.Direction
	Time      int64
}

// Refusal and end reasons: the stable vocabulary the engine's strategy_refused counter and replay reports use.
const (
	ReasonD1NoBias                = "d1_no_bias"
	ReasonH4NoPOI                 = "h4_no_poi"
	ReasonH4POIInvalidated        = "h4_poi_invalidated"
	ReasonH4POIMitigated          = "h4_poi_mitigated"
	ReasonH4POITooFar             = "h4_poi_too_far"
	ReasonPOIFailed               = "poi_failed"
	ReasonM30NoTrigger            = "m30_trigger_window_expired"
	ReasonNoM30POI                = "no_m30_poi"
	ReasonZoneBelowMinimumWidth   = "m30_zone_below_minimum_width"
	ReasonStopBeyondD1ATR         = "stop_beyond_d1_atr"
	ReasonInsufficientRoom        = "insufficient_room"
	ReasonH4SupplyBeforeTP1       = "h4_supply_before_tp1"
	ReasonRanAway                 = "ran_away"
	ReasonSetupExpired            = "setup_expired"
	ReasonInvalidatedAfterTrigger = "invalidated_after_trigger"
	ReasonD1BiasFlipped           = "d1_bias_flipped"
	ReasonM5NoConfirmation        = "m5_no_confirmation"
	ReasonM5Retry                 = "m5_retry_not_due"
	ReasonInvalidStopGeometry     = "invalid_stop_geometry"
	ReasonFramesNotReady          = "frames_not_ready"
)
