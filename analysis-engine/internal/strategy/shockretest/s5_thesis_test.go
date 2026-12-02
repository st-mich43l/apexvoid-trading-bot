package shockretest

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

func TestSameThesisNeedsAnotherFrameTheSameDirectionOverlappingBandsAndNearConfirmations(t *testing.T) {
	base := Setup{Frame: market.M5, Direction: market.Sell, ConfirmedAt: 1000, RetracementLow: 100, RetracementHigh: 110}
	m15 := base
	m15.Frame, m15.ConfirmedAt = market.M15, 1000+600
	if !sameThesis(base, m15) || !sameThesis(m15, base) {
		t.Fatal("two frames, the same band, two M5 bars apart: one thesis")
	}
	other := m15
	other.Direction = market.Buy
	far := m15
	far.ConfirmedAt = 1000 + 1500
	apart := m15
	apart.RetracementLow, apart.RetracementHigh = 120, 130
	sameFrame := base
	sameFrame.ConfirmedAt = 1300
	for name, s := range map[string]Setup{"direction": other, "five bars apart": far, "bands apart": apart, "same frame": sameFrame} {
		if sameThesis(base, s) {
			t.Errorf("%s is not one thesis", name)
		}
	}
}
