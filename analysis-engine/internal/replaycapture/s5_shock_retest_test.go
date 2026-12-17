package replaycapture_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

const s5ShockFixture = "testdata/shock_retest_xau_2026-12-01.json"

func s5Replay(t *testing.T, capture *replaycapture.Capture, id string, params map[string]any, rec *telemetry.Recorder) []opportunity.Candidate {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, other := range []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest", "supply", "demand", "order_block", "fvg"} {
		if other != id {
			off = append(off, other)
		}
	}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
	opts.StrategyParameters = map[string]map[string]any{id: mechanismParams(t, capture, id, params)}
	result, err := memoReplay(doc, capture, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	var out []opportunity.Candidate
	for _, c := range result.Discovered {
		if string(c.Strategy) == id {
			out = append(out, c)
		}
	}
	return out
}

const (
	s5SellCreated int64 = 1796073000 // 2026-11-30 21:10:00 UTC, SELL found on M5
	s5Reflect           = 8000.0
)

func s5Reflected(c *replaycapture.Capture, k float64) *replaycapture.Capture {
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

// s5Refusals sums strategy_refused{shock_retest} by frame and reason.
func s5Refusals(rec *telemetry.Recorder) map[string]int64 {
	_, counts := rec.Snapshot()
	out := map[string]int64{}
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Strategy == "shock_retest" {
			out[c.Timeframe+"/"+c.Reason] += c.Count
		}
	}
	return out
}

func s5Near(a, b float64) bool { return math.Abs(a-b) <= 0.02 }

func s5Only(t *testing.T, capture *replaycapture.Capture, params map[string]any, rec *telemetry.Recorder) opportunity.Candidate {
	t.Helper()
	list := s5Replay(t, capture, "shock_retest", params, rec)
	if len(list) != 1 || list[0].CreatedAt != s5SellCreated {
		t.Fatalf("want exactly the 30 Nov 21:10 setup, got %d: %+v", len(list), list)
	}
	return list[0]
}

// Real XAU bars (production Redis export): the retracement band of a down shock is 12 pips wide, under the 30-pip minimum entry zone, so v2 published it and the engine
// refused the thin zone. v3 widens the distal edge to the minimum: a 30-pip band whose proximal edge is where the retest was, the stop beyond the widened band and
// inside the 50-70 pip envelope (a stop under 50 is marked floor), the evidence code present.
func TestS5XAURealBarsPublishAWidenedBandShock(t *testing.T) {
	t.Parallel()
	c := s5Only(t, loadFixture(t, s5ShockFixture), nil, nil)
	if c.StrategyVersion != "v4" || !evidenceHas(c, strategyutil.EntryBandWidenedEvidence) || c.Direction != market.Sell {
		t.Fatalf("version %s direction %s evidence %v", c.StrategyVersion, c.Direction, c.Evidence)
	}
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
	width := (c.Entry.High - c.Entry.Low) / xauPip
	if width < 30-1e-6 || width > 30.5 {
		t.Fatalf("entry %.1f pips, want the 30-pip minimum: %+v", width, c.Entry)
	}
	stop := float64(c.Invalidation.Price)
	if stop <= c.Entry.High {
		t.Fatalf("SELL stop %.2f must be beyond the widened band %+v", stop, c.Entry)
	}
	if risk := stopPips(c); risk > 70+1e-6 || risk < 50-1e-6 && !evidenceHas(c, strategyutil.StopBudgetFloorEvidence) {
		t.Fatalf("stop %.1f pips: at most 70, and under 50 must be marked floor", risk)
	}
}

// The mirror image of the market gives the mirror image of the setup (SELL becomes BUY, every price p becomes 8000-p).
func TestS5MirroredMarketGivesTheMirroredSetup(t *testing.T) {
	t.Parallel()
	sell := s5Only(t, loadFixture(t, s5ShockFixture), nil, nil)
	buy := s5Only(t, s5Reflected(loadFixture(t, s5ShockFixture), s5Reflect), nil, nil)
	if buy.Direction != market.Buy || !s5Near(buy.Entry.Low, s5Reflect-sell.Entry.High) || !s5Near(buy.Entry.High, s5Reflect-sell.Entry.Low) ||
		!s5Near(float64(buy.Invalidation.Price), s5Reflect-float64(sell.Invalidation.Price)) {
		t.Fatalf("sell %+v stop %v, buy %+v stop %v", sell.Entry, sell.Invalidation.Price, buy.Entry, buy.Invalidation.Price)
	}
}

// Rollback: widen_to_minimum_zone false and structure_timeframes [M5] is v2: the 12-pip band is published as it is and the engine refuses the thin zone, so nothing
// publishes and the refusal is counted entry_zone_below_minimum_width (the defect this PR fixes).
func TestS5RollbackRestoresVersionTwo(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	rollback := map[string]any{"widen_to_minimum_zone": false, "structure_timeframes": []any{"M5"}}
	list := s5Replay(t, loadFixture(t, s5ShockFixture), "shock_retest", rollback, rec)
	if len(list) != 0 || s5Refusals(rec)["/entry_zone_below_minimum_width"] == 0 {
		t.Fatalf("the v2 band is refused by the engine: %d setups, %v", len(list), s5Refusals(rec))
	}
}

// New and moved refusals are counted on the frame the shock was found on, and the thin-zone refusal of the engine is gone.
func TestS5RefusalsCarryTheFrame(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	s5Only(t, loadFixture(t, s5ShockFixture), nil, rec)
	got := s5Refusals(rec)
	if got["M15/confluence_below_floor"] == 0 || got["M5/counter_shock"] == 0 || got["/entry_zone_below_minimum_width"] != 0 {
		t.Fatalf("%v", got)
	}
}

// No look-ahead: cut after the bar that created the setup it is identical; cut before that bar it does not exist.
func TestS5TruncatedHistoryIsIdentical(t *testing.T) {
	t.Parallel()
	cutAt := func(limit int64) *replaycapture.Capture {
		c := loadFixture(t, s5ShockFixture)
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
	full := s5Only(t, loadFixture(t, s5ShockFixture), nil, nil)
	same := s5Replay(t, cutAt(s5SellCreated+300), "shock_retest", nil, nil)
	if len(same) != 1 || same[0].ID != full.ID || same[0].Entry != full.Entry || same[0].Invalidation.Price != full.Invalidation.Price {
		t.Fatalf("cut at the setup's bar: %+v", same)
	}
	if early := s5Replay(t, cutAt(s5SellCreated), "shock_retest", nil, nil); len(early) != 0 {
		t.Fatalf("a bar earlier the setup does not exist yet: %+v", early)
	}
}
