package replaycapture_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

// Real bars (production Redis export). XAU 25 Nov 2026: v4 published a confirmed BUY thesis at 04:40 UTC (and a bare touch at 04:35, traded by production, +0.50 R); v5 reads the M15
// and H1 structures too, and an opposing M15/H1 structure above blocks its target. GBPUSD 26 Nov 01:30 UTC: a SELL whose zone lives on H1 (production traded it, +0.49 R).
const (
	s2XAUFixture          = "testdata/confluence_zone_xau_2026-11-25.json"
	s2GBPUSDFixture       = "testdata/confluence_zone_gbpusd_2026-11-26.json"
	s2XAUBuy        int64 = 1795581600 // 2026-11-25 04:40 UTC, confirmed under v4
	s2GBPUSDSell    int64 = 1795656600 // 2026-11-26 01:30 UTC, zone on H1
	s2Reflect             = 8000.0
	s2FXReflect           = 2.6
)

var s2Rollback = map[string]any{"require_confirmation": false, "structure_timeframes": []any{"M5"}}

func s2Replay(t *testing.T, capture *replaycapture.Capture, params map[string]any, rec *telemetry.Recorder) []opportunity.Candidate {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, id := range strategy.KnownIDs() {
		if id != "confluence_zone" {
			off = append(off, string(id))
		}
	}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
	opts.StrategyParameters = map[string]map[string]any{"confluence_zone": mechanismParams(t, capture, "confluence_zone", params)}
	result, err := memoReplay(doc, capture, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	var out []opportunity.Candidate
	for _, c := range result.Discovered {
		if string(c.Strategy) == "confluence_zone" {
			out = append(out, c)
		}
	}
	return out
}

func s2Confirmed(list []opportunity.Candidate) map[int64]opportunity.Candidate {
	out := map[int64]opportunity.Candidate{}
	for _, c := range list {
		if evidenceHas(c, "m5_confluence_reaction") {
			out[c.CreatedAt] = c
		}
	}
	return out
}

func s2Refusals(rec *telemetry.Recorder) map[string]int64 {
	_, counts := rec.Snapshot()
	out := map[string]int64{}
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Strategy == "confluence_zone" {
			out[c.Timeframe+"/"+c.Reason] += c.Count
		}
	}
	return out
}

// The rollback (require_confirmation false, structure_timeframes [M5]) is v4: the confirmed BUY of 04:40 and the bare touch at 04:35 are published.
func TestS2RollbackRestoresTheV4XAUThesis(t *testing.T) {
	t.Parallel()
	list := s2Replay(t, loadFixture(t, s2XAUFixture), s2Rollback, nil)
	buy, ok := s2Confirmed(list)[s2XAUBuy]
	if !ok || buy.Direction != market.Buy || buy.Structure != nil {
		t.Fatalf("the v4 confirmed BUY is published on M5 structure: %+v", buy)
	}
	var bare bool
	for _, c := range list {
		bare = bare || evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence)
	}
	if !bare {
		t.Fatal("v4 publishes bare touches")
	}
	if risk := stopPips(buy); risk > 70+1e-6 {
		t.Fatalf("stop %.1f pips", risk)
	}
}

// v5 reads the higher frames' structures, so the same XAU thesis is blocked by the opposing structure above it: nothing publishes, no bare touch, and the refusal is counted.
func TestS2V5RefusesTheXAUThesisAnOpposingHigherFrameStructureBlocks(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	list := s2Replay(t, loadFixture(t, s2XAUFixture), nil, rec)
	for _, c := range list {
		if evidenceHas(c, "m5_confluence_reaction") || evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence) {
			t.Fatalf("no executable setup in the window: %+v", c.Evidence)
		}
	}
	if got := s2Refusals(rec); got["M5/target_blocked_by_opposing_structure"] == 0 {
		t.Fatalf("the blocked target must be counted: %v", got)
	}
}

// BUY and SELL are mirrors: the rollback's XAU thesis reflected about a pivot is the SELL with the mirrored entry and stop.
func TestS2MirroredMarketGivesTheMirroredSetup(t *testing.T) {
	t.Parallel()
	buy := s2Confirmed(s2Replay(t, loadFixture(t, s2XAUFixture), s2Rollback, nil))[s2XAUBuy]
	sell, ok := s2Confirmed(s2Replay(t, s5Reflected(loadFixture(t, s2XAUFixture), s2Reflect), s2Rollback, nil))[s2XAUBuy]
	near := func(a, b float64) bool { return math.Abs(a-b) <= 0.02 }
	if !ok || sell.Direction != market.Sell || !near(sell.Entry.Low, s2Reflect-buy.Entry.High) || !near(sell.Entry.High, s2Reflect-buy.Entry.Low) ||
		!near(float64(sell.Invalidation.Price), s2Reflect-float64(buy.Invalidation.Price)) {
		t.Fatalf("buy %+v stop %v, sell %+v stop %v", buy.Entry, buy.Invalidation.Price, sell.Entry, sell.Invalidation.Price)
	}
}

// A zone whose lowest supporting structure lives on H1 is published on that frame: the structure the engine withdraws it on, the frame evidence, a confirmed reaction only.
func TestS2H1ZoneIsPublishedOnItsFrame(t *testing.T) {
	t.Parallel()
	c, ok := s2Confirmed(s2Replay(t, loadFixture(t, s2GBPUSDFixture), nil, nil))[s2GBPUSDSell]
	if !ok {
		t.Fatal("the 26 Nov 01:30 SELL (traded by production, +0.49 R) is published by v5")
	}
	if c.StrategyVersion != "v6" || c.Direction != market.Sell || c.StructureTimeframe != market.H1 || c.Structure == nil || c.Structure.Timeframe != market.H1 || !evidenceHas(c, "structure_tf_h1") {
		t.Fatalf("version %s frame %q structure %+v evidence %v", c.StrategyVersion, c.StructureTimeframe, c.Structure, c.Evidence)
	}
	if evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence) || c.Reaction == nil {
		t.Fatalf("a confirmed reaction only: %v", c.Evidence)
	}
	if float64(c.Invalidation.Price) <= c.Entry.High {
		t.Fatalf("SELL stop %v must be beyond the band %+v", c.Invalidation.Price, c.Entry)
	}
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
}

func TestS2H1ZoneMirrorAndRollback(t *testing.T) {
	t.Parallel()
	sell := s2Confirmed(s2Replay(t, loadFixture(t, s2GBPUSDFixture), nil, nil))[s2GBPUSDSell]
	buy, ok := s2Confirmed(s2Replay(t, s5Reflected(loadFixture(t, s2GBPUSDFixture), s2FXReflect), nil, nil))[s2GBPUSDSell]
	if !ok || buy.Direction != market.Buy || buy.StructureTimeframe != market.H1 || math.Abs(buy.Entry.Low-(s2FXReflect-sell.Entry.High)) > 1e-6 ||
		math.Abs(float64(buy.Invalidation.Price)-(s2FXReflect-float64(sell.Invalidation.Price))) > 1e-6 {
		t.Fatalf("sell %+v stop %v, buy %+v stop %v", sell.Entry, sell.Invalidation.Price, buy.Entry, buy.Invalidation.Price)
	}
	for _, c := range s2Replay(t, loadFixture(t, s2GBPUSDFixture), s2Rollback, nil) {
		if c.CreatedAt == s2GBPUSDSell && c.StructureTimeframe == market.H1 {
			t.Fatal("the rollback reads M5 structures only")
		}
	}
}

// No look-ahead: cut after the bar that confirmed the setup it is identical; cut before that bar it does not exist.
func TestS2TruncatedHistoryIsIdentical(t *testing.T) {
	t.Parallel()
	cutAt := func(limit int64) *replaycapture.Capture {
		c := loadFixture(t, s2GBPUSDFixture)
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
	full := s2Confirmed(s2Replay(t, loadFixture(t, s2GBPUSDFixture), nil, nil))[s2GBPUSDSell]
	same, ok := s2Confirmed(s2Replay(t, cutAt(s2GBPUSDSell+300), nil, nil))[s2GBPUSDSell]
	if !ok || same.ID != full.ID || same.Entry != full.Entry || same.Invalidation.Price != full.Invalidation.Price {
		t.Fatalf("cut at the setup's bar: %+v", same)
	}
	if _, early := s2Confirmed(s2Replay(t, cutAt(s2GBPUSDSell), nil, nil))[s2GBPUSDSell]; early {
		t.Fatal("a bar earlier the setup does not exist yet")
	}
}
