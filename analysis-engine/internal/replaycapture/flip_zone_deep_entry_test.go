package replaycapture_test

// Flip Zone v7 (FZ-1): the entry band gets the deep-entry fit every other zone strategy has (strategyutil.StopBudget.Fit, PR-E1). Before, a flip zone whose proximal edge was
// beyond the instrument stop cap was refused ("never tightened, neither the entry nor the invalidation is moved"), while Demand, Supply, FVG, Order Block and Key Level cut the
// band to the part from which the stop is within the cap. On the production XAU bars of 14-18 Nov the five flip setups below were refused at their proximal edge by the 70 pip cap
// (the shipped stop buffer puts the invalidation past most zones), which is why Flip Zone almost never traded. The invalidation never moves; only the band is cut.
//
// The two setups v6 already published (flipM5Sell, flipM15Buy, asserted in flip_zone_multi_tf_test.go) are untouched; the others carry stop_budget_deep_entry: the fit only adds.

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

const xauStopCapPips = 70.0

func flipCandidates(t *testing.T) []opportunity.Candidate {
	t.Helper()
	return replayFlipZone(t, loadFixture(t, flipFixture), nil)
}

func proximal(c opportunity.Candidate) float64 {
	if c.Direction == market.Sell {
		return c.Entry.Low
	}
	return c.Entry.High
}

func TestFlipZoneDeepEntryPublishesWhatTheStopCapRefusedAndNothingElseMoves(t *testing.T) {
	t.Parallel()
	list := flipCandidates(t)
	cut := 0
	for _, c := range list {
		if err := c.Validate(); err != nil {
			t.Fatalf("every candidate must validate: %v", err)
		}
		risk := abs(proximal(c)-float64(c.Invalidation.Price)) / 0.1
		if risk > xauStopCapPips+1e-6 {
			t.Fatalf("the stop from the proximal edge must be within the %v pip cap, got %.2f: %+v", xauStopCapPips, risk, c.Entry)
		}
		if c.Structure == nil || c.Entry.Low < c.Structure.Low-1e-6 || c.Entry.High > c.Structure.High+1e-6 {
			t.Fatalf("the entry band stays inside the structure it was cut from: entry %+v structure %+v", c.Entry, c.Structure)
		}
		if evidenceHas(c, "stop_budget_deep_entry") {
			cut++
		}
	}
	if cut < 3 {
		t.Fatalf("v6 refused these at the cap; the fit must publish at least three of them with their evidence code, got %d of %d", cut, len(list))
	}
	// The two setups v6 published are exactly as v6 published them.
	if m5 := findAt(list, flipM5Sell, market.Sell); m5 == nil || evidenceHas(*m5, "stop_budget_deep_entry") || !near(m5.Entry.Low, 3844.13) || !near(m5.Entry.High, 3849.13) || !near(float64(m5.Invalidation.Price), 3851.01) {
		t.Fatalf("a setup within the cap is untouched: %+v", m5)
	}
	if m15 := findAt(list, flipM15Buy, market.Buy); m15 == nil || evidenceHas(*m15, "stop_budget_deep_entry") || !near(m15.Entry.Low, 3728.99) || !near(m15.Entry.High, 3734) || !near(float64(m15.Invalidation.Price), 3727.1) {
		t.Fatalf("a setup within the cap is untouched: %+v", m15)
	}
}

// The cut band is the deepest part of the zone from which the stop is exactly the cap: the cut edge sits one cap from the invalidation, on the tick.
func TestFlipZoneDeepEntryCutsTheBandToTheCapAndKeepsTheFarEdge(t *testing.T) {
	t.Parallel()
	for _, c := range flipCandidates(t) {
		if !evidenceHas(c, "stop_budget_deep_entry") {
			continue
		}
		if c.Direction == market.Sell {
			if !near2(c.Entry.Low, float64(c.Invalidation.Price)-xauStopCapPips*0.1) {
				t.Fatalf("SELL: the proximal edge risks exactly the cap: entry %+v invalidation %v", c.Entry, c.Invalidation.Price)
			}
		} else if !near2(c.Entry.High, float64(c.Invalidation.Price)+xauStopCapPips*0.1) {
			t.Fatalf("BUY: the proximal edge risks exactly the cap: entry %+v invalidation %v", c.Entry, c.Invalidation.Price)
		}
	}
}

func abs(v float64) float64 {
	if v < 0 {
		return -v
	}
	return v
}
