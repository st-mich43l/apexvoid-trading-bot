package opportunity

import (
	"fmt"
	"math"
)

// Swing stages. A swing plan is built in three stages and only the last one can be executed: armed (an H4 point of interest is near price, a plan card and no
// order), m30_setup (the M30 trigger formed; the entry zone and the stop are fixed, the M5 confirmation is awaited) and executable (the M5 confirmation closed).
const (
	SwingStageArmed      = "armed"
	SwingStageM30Setup   = "m30_setup"
	SwingStageExecutable = "executable"
	// SwingStageEnded is reported (never published as an opportunity) for a setup the strategy had reported and that has since ended, with the reason.
	SwingStageEnded = "ended"
)

// Swing event kinds: what happened on the way to a swing opportunity that no published stage records.
const (
	SwingEventM5Touch     = "m5_touch"
	SwingEventM5Confirmed = "m5_confirmed"
	// SwingEventRefused carries the strategy's refusal (or end) reason.
	SwingEventRefused = "refused"
)

// SwingEvent is one such fact. Key identifies it, so a consumer that reads the same set again counts it once. At is the close of the bar that first reported it.
type SwingEvent struct {
	Kind   string `json:"kind"`
	Key    string `json:"key"`
	Reason string `json:"reason,omitempty"`
	At     int64  `json:"at"`
}

// SwingContext is the whole technical analysis behind a htf_swing plan, in the strategy's own terms: the D1 bias, the H4 point of interest, the M30 trigger and
// entry zone, the M5 confirmation, the ATRs, and every target candidate with its keep-or-drop reason. It is descriptive: the Algo Bot writes the plan's narrative
// from these fields alone and never reads a fact that is not here. Every time is the OPEN time of a closed bar (Unix seconds); every price is in price units.
type SwingContext struct {
	Stage     string `json:"stage"`
	Direction string `json:"direction"`
	// POIID is the identity of the H4 point of interest (its anchor and the side): one plan card per POI, every later stage a reply in its thread. SetupID is the
	// deterministic identity of the M30 setup (the point of interest, the side and the M30 trigger bar); empty while only armed.
	POIID   string `json:"poi_id"`
	SetupID string `json:"setup_id,omitempty"`
	// Reason and EndedAt are set on an ended stage: why the setup ended and when (the close of the bar that ended it).
	Reason  string `json:"reason,omitempty"`
	EndedAt int64  `json:"ended_at,omitempty"`

	D1  SwingD1   `json:"d1"`
	H4  SwingH4   `json:"h4"`
	M30 *SwingM30 `json:"m30,omitempty"`
	M5  *SwingM5  `json:"m5,omitempty"`
	ATR SwingATR  `json:"atr"`

	// Invalidation is the price beyond which the thesis is wrong (before the buffer); Stop is the published technical stop; StopPips is its distance from the
	// worst entry (the proximal edge of the entry zone, whose stop distance is the largest). ValidUntil is the setup's own expiry.
	Invalidation float64 `json:"invalidation,omitempty"`
	Stop         float64 `json:"stop,omitempty"`
	StopPips     float64 `json:"stop_pips,omitempty"`
	ValidUntil   int64   `json:"valid_until,omitempty"`

	Targets    []SwingTarget          `json:"targets,omitempty"`
	Candidates []SwingTargetCandidate `json:"target_candidates,omitempty"`
}

// SwingLevel is one named price.
type SwingLevel struct {
	Price float64 `json:"price"`
	Label string  `json:"label"`
	// Source is the kind of level (swing_high, equal_highs, pdh, pwh, supply_zone, keylevel) and Frame the frame it was read on.
	Source string `json:"source"`
	Frame  string `json:"frame"`
}

// SwingD1 is the daily bias.
type SwingD1 struct {
	Bias string `json:"bias"`
	// BreakLevel and BreakTime are the swing the last D1 break went through and the open time of the bar that closed through it.
	BreakLevel float64 `json:"break_level"`
	BreakTime  int64   `json:"break_time"`
	// Protected is the D1 protected swing (the higher low of a bullish bias, the lower high of a bearish one).
	Protected float64 `json:"protected"`
	// RangeLow and RangeHigh are the D1 dealing range; PD is the price's position in it (0 = at the low, 1 = at the high).
	RangeLow  float64 `json:"range_low"`
	RangeHigh float64 `json:"range_high"`
	PD        float64 `json:"pd"`
	// Draw is the nearest unswept D1 liquidity in the trade direction.
	Draw *SwingLevel `json:"draw,omitempty"`
}

// SwingH4 is the point of interest.
type SwingH4 struct {
	Low        float64 `json:"low"`
	High       float64 `json:"high"`
	Proximal   float64 `json:"proximal"`
	Distal     float64 `json:"distal"`
	Strength   string  `json:"strength"`
	AnchorTime int64   `json:"anchor_time"`
	// BreakLevel and BreakTime are the H4 swing the leg that left the zone went through and the open time of the bar that closed through it.
	BreakLevel float64 `json:"break_level"`
	BreakTime  int64   `json:"break_time"`
}

// SwingM30 is the M30 trigger and the entry zone.
type SwingM30 struct {
	TouchTime    int64   `json:"touch_time"`
	Swept        bool    `json:"swept"`
	SweptLevel   float64 `json:"swept_level,omitempty"`
	SweepSource  string  `json:"sweep_source,omitempty"`
	ChochLevel   float64 `json:"choch_level"`
	ChochTime    int64   `json:"choch_time"`
	ChochBodyATR float64 `json:"choch_body_atr"`
	// ProtectedLow is the extreme of the CHoCH leg (the low of a BUY) and ProtectedTime the bar that printed it.
	ProtectedLow  float64 `json:"protected"`
	ProtectedTime int64   `json:"protected_time"`
	ZoneLow       float64 `json:"zone_low"`
	ZoneHigh      float64 `json:"zone_high"`
	ZoneWidened   bool    `json:"zone_widened"`
}

// SwingBand is a price band.
type SwingBand struct {
	Low  float64 `json:"low"`
	High float64 `json:"high"`
}

// SwingM5 is the execution frame's confirmation.
type SwingM5 struct {
	TouchTime        int64  `json:"touch_time"`
	Confirmation     string `json:"confirmation"`
	ConfirmationTime int64  `json:"confirmation_time"`
	// Level is the M5 swing the CHoCH closed through (0 for a pattern confirmation).
	Level float64 `json:"level,omitempty"`
	// RefinedEntry is an M5 zone inside the M30 zone, published as evidence only: the entry stays the M30 zone.
	RefinedEntry *SwingBand `json:"refined_entry,omitempty"`
}

// SwingATR is the Wilder ATR(14) of each frame the strategy reads.
type SwingATR struct {
	D1  float64 `json:"d1"`
	H4  float64 `json:"h4"`
	M30 float64 `json:"m30"`
	M5  float64 `json:"m5"`
}

// SwingTarget is one published target: its price, its distance in R from the worst (proximal) entry and what it is.
type SwingTarget struct {
	Price  float64 `json:"price"`
	R      float64 `json:"r"`
	Label  string  `json:"label"`
	Source string  `json:"source"`
	Frame  string  `json:"frame"`
}

// SwingTargetCandidate is one level considered as a target and the verdict: kept, or the reason it was dropped.
type SwingTargetCandidate struct {
	Price  float64 `json:"price"`
	R      float64 `json:"r"`
	Label  string  `json:"label"`
	Source string  `json:"source"`
	Frame  string  `json:"frame"`
	Kept   bool    `json:"kept"`
	Reason string  `json:"reason"`
}

func (s *SwingContext) clone() *SwingContext {
	if s == nil {
		return nil
	}
	c := *s
	if s.D1.Draw != nil {
		draw := *s.D1.Draw
		c.D1.Draw = &draw
	}
	if s.M30 != nil {
		m30 := *s.M30
		c.M30 = &m30
	}
	if s.M5 != nil {
		m5 := *s.M5
		if s.M5.RefinedEntry != nil {
			band := *s.M5.RefinedEntry
			m5.RefinedEntry = &band
		}
		c.M5 = &m5
	}
	c.Targets = append([]SwingTarget(nil), s.Targets...)
	c.Candidates = append([]SwingTargetCandidate(nil), s.Candidates...)
	return &c
}

// Clone is a deep copy.
func (s *SwingContext) Clone() *SwingContext { return s.clone() }

// Validate is the contract of an EXECUTABLE swing opportunity: the M30 and M5 stages exist, the technical stop is on the right side of the entry, and every
// target is a labelled price beyond the entry. Armed and m30_setup stages carry less and are never published as opportunities.
func (s *SwingContext) validateExecutable(c Candidate) error {
	if s.Stage != SwingStageExecutable {
		return fmt.Errorf("opportunity: a swing opportunity must carry the executable stage, got %q", s.Stage)
	}
	if s.Direction != string(c.Direction) {
		return fmt.Errorf("opportunity: swing context direction must match the opportunity")
	}
	if s.POIID == "" || s.SetupID == "" || s.M30 == nil || s.M5 == nil {
		return fmt.Errorf("opportunity: an executable swing needs its setup id and its M30 and M5 stages")
	}
	if s.M5.Confirmation == "" || s.M5.ConfirmationTime <= 0 {
		return fmt.Errorf("opportunity: an executable swing needs its M5 confirmation")
	}
	for _, v := range []float64{s.Stop, s.StopPips, s.Invalidation, s.ATR.D1, s.ATR.H4, s.ATR.M30, s.ATR.M5} {
		if math.IsNaN(v) || math.IsInf(v, 0) || v <= 0 {
			return fmt.Errorf("opportunity: swing stop, stop pips, invalidation and ATRs must be finite and positive")
		}
	}
	if len(s.Targets) == 0 || len(s.Targets) != len(c.Targets) {
		return fmt.Errorf("opportunity: swing targets must mirror the opportunity's targets")
	}
	for i, target := range s.Targets {
		if target.Label == "" || target.R <= 0 || target.Price != float64(c.Targets[i].Price.Price) {
			return fmt.Errorf("opportunity: swing target %d must be a labelled price with positive R equal to the opportunity target", i)
		}
	}
	if s.Stop != float64(c.Invalidation.Price) {
		return fmt.Errorf("opportunity: the swing stop must be the opportunity's invalidation")
	}
	return nil
}
