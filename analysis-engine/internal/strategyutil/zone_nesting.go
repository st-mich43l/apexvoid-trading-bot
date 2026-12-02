package strategyutil

import "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"

// ZoneRef is one published zone for the duplicate-thesis rule: the frame it was found on and its whole structural band (never the clipped entry slice).
type ZoneRef struct {
	Timeframe market.Timeframe
	Low, High float64
}

// NestedInHigherFrame reports, for each zone, whether another zone of the SAME strategy on a strictly longer frame contains it (its band lies inside the other's,
// within tolerance price units). A zone nested in a higher-frame zone is the same thesis seen on a smaller scale: the strategy publishes the higher frame (the
// order of PreferHigherTimeframe) and counts the nested one as duplicate_thesis. Zones on the same frame are distinct structures and never nest each other.
//
// innerFrame limits which zones can be reported nested (empty: every frame). The strategies pass M5, the frame S1 adds, so the configuration without M5 keeps the
// candidates of the previous version exactly (the documented rollback).
//
// It only computes: which candidates are one thesis and what to do with the nested ones is the strategy's decision. Input order is irrelevant to the result.
func NestedInHigherFrame(zones []ZoneRef, tolerance float64, innerFrame market.Timeframe) []bool {
	if tolerance < 0 {
		tolerance = 0
	}
	nested := make([]bool, len(zones))
	for i, inner := range zones {
		if innerFrame != "" && inner.Timeframe != innerFrame {
			continue
		}
		innerMinutes, innerKnown := inner.Timeframe.Minutes()
		if !innerKnown {
			continue
		}
		for j, outer := range zones {
			if i == j {
				continue
			}
			outerMinutes, outerKnown := outer.Timeframe.Minutes()
			if !outerKnown || outerMinutes <= innerMinutes {
				continue
			}
			if inner.Low >= outer.Low-tolerance && inner.High <= outer.High+tolerance {
				nested[i] = true
				break
			}
		}
	}
	return nested
}
