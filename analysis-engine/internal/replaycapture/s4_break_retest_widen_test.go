package replaycapture_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

const (
	s4SellFixture = "testdata/break_retest_xau_2026-11-23.json"
	s4BuyFixture  = "testdata/break_retest_xau_2026-12-01.json"
)

// reflect returns the capture with every price p replaced by k-p (high and low swapped): a mirror image of the market, positive prices kept.
func reflect(c *replaycapture.Capture, k float64) *replaycapture.Capture {
	out := *c
	out.Timeframes = map[string][][]float64{}
	for tf, rows := range c.Timeframes {
		mirrored := make([][]float64, len(rows))
		for i, r := range rows {
			mirrored[i] = []float64{r[0], k - r[1], k - r[3], k - r[2], k - r[4], r[5]}
		}
		out.Timeframes[tf] = mirrored
	}
	return &out
}

const (
	s4SellCreated int64 = 1795453200 // 2026-11-23 17:00:00 UTC, SELL, M5 structure
	s4BuyCreated  int64 = 1796156400 // 2026-12-01 20:20:00 UTC, BUY, M5 structure
	s4Reflect           = 8000.0
)

func s4Only(t *testing.T, fixture string, createdAt int64, dir market.Direction, params map[string]any) opportunity.Candidate {
	t.Helper()
	list := replayBreakRetest(t, loadFixture(t, fixture), params, nil)
	if len(list) != 1 || list[0].CreatedAt != createdAt || list[0].Direction != dir {
		t.Fatalf("%s: want exactly the %s setup at %d, got %d setups: %+v", fixture, dir, createdAt, len(list), list)
	}
	return list[0]
}

// Real XAU bars (production Redis export): the retest band of a broken key level is 10 pips wide, under the 30-pip minimum entry zone, so v4 never published it (the
// engine refused the thin zone). v5 widens the distal edge to the minimum: a 30-pip band whose proximal edge is where the retest was, the stop beyond the protected
// structure and the widened band and inside the 50-70 pip envelope, the structure still the retest band, with the evidence code.
func TestS4XAURealBarsPublishAWidenedBandSellAndBuy(t *testing.T) {
	for _, tc := range []struct {
		fixture string
		created int64
		dir     market.Direction
	}{{s4SellFixture, s4SellCreated, market.Sell}, {s4BuyFixture, s4BuyCreated, market.Buy}} {
		c := s4Only(t, tc.fixture, tc.created, tc.dir, nil)
		if c.StrategyVersion != "v5" || c.StructureTimeframe != market.M5 || !evidenceHas(c, strategyutil.EntryBandWidenedEvidence) || !evidenceHas(c, "m5_retest_rejection") || evidenceHas(c, "candle_confirmation_optional") {
			t.Errorf("%s: version %s frame %s evidence %v", tc.dir, c.StrategyVersion, c.StructureTimeframe, c.Evidence)
		}
		if err := c.Validate(); err != nil {
			t.Errorf("%s: %v", tc.dir, err)
		}
		width := (c.Entry.High - c.Entry.Low) / xauPip
		structure := (c.Structure.High - c.Structure.Low) / xauPip
		if width < 30-1e-6 || width > 30.5 || structure >= 30 || c.Structure.Low < c.Entry.Low-0.02 || c.Structure.High > c.Entry.High+0.02 {
			t.Errorf("%s: entry %.1f pips (30 minimum), retest band %.1f pips inside it: %+v %+v", tc.dir, width, structure, c.Entry, c.Structure)
		}
		risk := stopPips(c)
		if risk > 70+1e-6 || risk < 50-1e-6 && !evidenceHas(c, strategyutil.StopBudgetFloorEvidence) {
			t.Errorf("%s: stop %.1f pips from the proximal edge: at most 70, and a stop under 50 must be marked floor (execution widens it)", tc.dir, risk)
		}
		stop := float64(c.Invalidation.Price)
		if tc.dir == market.Sell {
			// SELL: the proximal edge is the low and stays on the retest band; the stop is above the widened band.
			if stop <= c.Entry.High || stop <= c.Structure.High || math.Abs(c.Entry.Low-c.Structure.Low) > 0.02 {
				t.Errorf("sell: stop %.2f entry %+v structure %+v", stop, c.Entry, c.Structure)
			}
		} else if stop >= c.Entry.Low || stop >= c.Structure.Low || math.Abs(c.Entry.High-c.Structure.High) > 0.02 {
			t.Errorf("buy: stop %.2f entry %+v structure %+v", stop, c.Entry, c.Structure)
		}
	}
}

// The mirror image of the market gives the mirror image of the setup (SELL becomes BUY, every price p becomes 8000-p).
func TestS4MirroredMarketGivesTheMirroredSetup(t *testing.T) {
	sell := s4Only(t, s4SellFixture, s4SellCreated, market.Sell, nil)
	list := replayBreakRetest(t, reflect(loadFixture(t, s4SellFixture), s4Reflect), nil, nil)
	if len(list) != 1 || list[0].Direction != market.Buy || list[0].CreatedAt != s4SellCreated {
		t.Fatalf("the reflected market publishes the mirrored BUY: %+v", list)
	}
	buy := list[0]
	if !near2(buy.Entry.Low, s4Reflect-sell.Entry.High) || !near2(buy.Entry.High, s4Reflect-sell.Entry.Low) || !near2(float64(buy.Invalidation.Price), s4Reflect-float64(sell.Invalidation.Price)) ||
		!near2(buy.Structure.Low, s4Reflect-sell.Structure.High) || !near2(buy.Structure.High, s4Reflect-sell.Structure.Low) {
		t.Fatalf("mirror: sell %+v stop %v, buy %+v stop %v", sell.Entry, sell.Invalidation.Price, buy.Entry, buy.Invalidation.Price)
	}
}

func near2(a, b float64) bool { return math.Abs(a-b) <= 0.02 }

// Rollback: widen_to_minimum_zone false is v4: the 10-pip retest band is published as it is and the engine refuses the thin zone, so nothing publishes and the refusal
// is counted entry_zone_below_minimum_width (the defect this PR fixes).
func TestS4RollbackRestoresVersionFour(t *testing.T) {
	for _, fixture := range []string{s4SellFixture, s4BuyFixture} {
		rec := telemetry.NewRecorder()
		list := replayBreakRetest(t, loadFixture(t, fixture), map[string]any{"widen_to_minimum_zone": false}, rec)
		if len(list) != 0 || refusals(rec)["/entry_zone_below_minimum_width"] == 0 {
			t.Fatalf("%s: the v4 band is refused by the engine: %d setups, %v", fixture, len(list), refusals(rec))
		}
	}
}

// New and moved refusals are counted: a stop that no deeper entry brings inside the cap, or a cut band under the minimum zone, is risk_exceeds_execution_envelope on
// the frame it was found on (never a compressed stop).
func TestS4RefusalsAreCountedOnTheStructureFrame(t *testing.T) {
	for _, fixture := range []string{s4SellFixture, s4BuyFixture} {
		rec := telemetry.NewRecorder()
		replayBreakRetest(t, loadFixture(t, fixture), nil, rec)
		got := refusals(rec)
		if got["M5/risk_exceeds_execution_envelope"] == 0 || got["/entry_zone_below_minimum_width"] != 0 {
			t.Fatalf("%s: %v", fixture, got)
		}
	}
}

// No look-ahead: cut after the bar that created the setup it is identical; cut before that bar it does not exist.
func TestS4TruncatedHistoryIsIdentical(t *testing.T) {
	cutAt := func(fixture string, limit int64) *replaycapture.Capture {
		c := loadFixture(t, fixture)
		for tf, rows := range c.Timeframes {
			var kept [][]float64
			for _, r := range rows {
				if int64(r[0]) < limit {
					kept = append(kept, r)
				}
			}
			c.Timeframes[tf] = kept
		}
		return c
	}
	for _, tc := range []struct {
		fixture string
		created int64
		dir     market.Direction
	}{{s4SellFixture, s4SellCreated, market.Sell}, {s4BuyFixture, s4BuyCreated, market.Buy}} {
		full := s4Only(t, tc.fixture, tc.created, tc.dir, nil)
		same := replayBreakRetest(t, cutAt(tc.fixture, tc.created+300), nil, nil)
		if len(same) != 1 || same[0].ID != full.ID || same[0].Entry != full.Entry || same[0].Invalidation.Price != full.Invalidation.Price {
			t.Fatalf("%s: cut at the setup's bar: %+v", tc.dir, same)
		}
		if early := replayBreakRetest(t, cutAt(tc.fixture, tc.created), nil, nil); len(early) != 0 {
			t.Fatalf("%s: a bar earlier the setup does not exist yet: %+v", tc.dir, early)
		}
	}
}
