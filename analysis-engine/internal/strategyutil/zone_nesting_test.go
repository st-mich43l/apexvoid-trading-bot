package strategyutil

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

func TestNestedInHigherFrameOnlyNestsAcrossStrictlyLongerFrames(t *testing.T) {
	zones := []ZoneRef{
		{market.H1, 100, 110}, {market.M15, 102, 106}, {market.M5, 103, 105}, // one thesis seen on three frames
		{market.M5, 120, 123},  // a different structure
		{market.M5, 108, 113},  // only partly inside the H1 zone
		{market.M15, 102, 106}, // the same band on the same frame as another zone: never nested by it
	}
	got := NestedInHigherFrame(zones, 0.05, "")
	want := []bool{false, true, true, false, false, true}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("zone %d (%s %v-%v): nested=%v, want %v", i, zones[i].Timeframe, zones[i].Low, zones[i].High, got[i], want[i])
		}
	}
}

func TestNestedInHigherFrameHonoursTheToleranceAndIgnoresOrder(t *testing.T) {
	outer, inner := ZoneRef{market.M15, 100, 110}, ZoneRef{market.M5, 99.96, 105}
	if got := NestedInHigherFrame([]ZoneRef{inner, outer}, 0.05, ""); !got[0] || got[1] {
		t.Fatalf("a band poking out by less than the tolerance is nested: %v", got)
	}
	if got := NestedInHigherFrame([]ZoneRef{outer, inner}, 0.01, ""); got[0] || got[1] {
		t.Fatalf("beyond the tolerance it is a different structure: %v", got)
	}
	if got := NestedInHigherFrame([]ZoneRef{{"BAD", 1, 2}, {market.H1, 0, 10}}, 0, ""); got[0] || got[1] {
		t.Fatalf("an unknown frame is never nested: %v", got)
	}
}

func TestNestedInHigherFrameCanLimitWhichFrameIsNested(t *testing.T) {
	zones := []ZoneRef{{market.H1, 100, 110}, {market.M15, 102, 106}, {market.M5, 103, 105}}
	got := NestedInHigherFrame(zones, 0.05, market.M5)
	if got[0] || got[1] || !got[2] {
		t.Fatalf("only the M5 zone is reported nested (the M15 zone inside the H1 zone keeps its previous behaviour): %v", got)
	}
}
