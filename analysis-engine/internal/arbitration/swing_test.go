package arbitration

import (
	"reflect"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

// An HTF swing candidate changes no intraday decision, whatever its direction or quality, and is never itself suppressed by one.
func TestSwingCandidateNeitherSuppressesNorIsSuppressed(t *testing.T) {
	cfg := Config{ConflictMarginQuality: 0.15, InPlayATR: 1.5}
	technical := &opportunity.TechnicalContext{ATR: 5}
	intraday := []opportunity.Candidate{
		{ID: "a", Direction: market.Buy, StructuralID: "z1", Entry: opportunity.EntryZone{Low: 99, High: 101}, Quality: opportunity.StrategyQuality{Overall: 0.5}, Technical: technical},
		{ID: "b", Direction: market.Buy, StructuralID: "z2", Entry: opportunity.EntryZone{Low: 98, High: 100.5}, Quality: opportunity.StrategyQuality{Overall: 0.4}, Technical: technical},
	}
	want := ArbitrateInPlay(intraday, cfg, 100)
	swing := opportunity.Candidate{
		ID: "s", Direction: market.Sell, StructuralID: "poi", Entry: opportunity.EntryZone{Low: 130, High: 140},
		Quality: opportunity.StrategyQuality{Overall: 0.99}, Technical: technical, Swing: &opportunity.SwingContext{},
	}
	got := ArbitrateInPlay(append(append([]opportunity.Candidate(nil), intraday...), swing), cfg, 100)
	var rest []Decision
	var own *Decision
	for i := range got {
		if got[i].CandidateID == "s" {
			own = &got[i]
			continue
		}
		rest = append(rest, got[i])
	}
	if !reflect.DeepEqual(rest, want) {
		t.Fatalf("intraday decisions changed by the swing candidate:\n got %+v\nwant %+v", rest, want)
	}
	if own == nil || own.Status == StatusSuppressed || own.Status == StatusConflictHeld {
		t.Fatalf("swing candidate must not be suppressed or held, got %+v", own)
	}
}
