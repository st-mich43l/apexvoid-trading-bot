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

// Real XAU bars (production Redis export, 1-2 Dec 2026). v5 published the 2 Dec pullback as an M1 touch at 17:02 UTC (a bare touch, `candle_confirmation_optional`); v6 publishes the same
// thesis when the M5 candle confirms it, at 17:20 UTC, with no M1 bar read.
const (
	s6Fixture         = "testdata/impulse_pullback_xau_2026-12-02.json"
	s6V6Created int64 = 1796232000 // 2026-12-02 17:20 UTC, BUY confirmed on M5
	s6V5Created int64 = 1796230920 // 2026-12-02 17:02 UTC, the v5 M1 touch
	s6Reflect         = 8000.0
)

func s6Replay(t *testing.T, capture *replaycapture.Capture, params map[string]any, rec *telemetry.Recorder) []opportunity.Candidate {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, id := range strategy.KnownIDs() {
		if id != "impulse_pullback" {
			off = append(off, string(id))
		}
	}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
	if params != nil {
		opts.StrategyParameters = map[string]map[string]any{"impulse_pullback": params}
	}
	result, err := memoReplay(doc, capture, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	var out []opportunity.Candidate
	for _, c := range result.Discovered {
		if string(c.Strategy) == "impulse_pullback" {
			out = append(out, c)
		}
	}
	return out
}

func s6At(t *testing.T, list []opportunity.Candidate, created int64) opportunity.Candidate {
	t.Helper()
	for _, c := range list {
		if c.CreatedAt == created {
			return c
		}
	}
	t.Fatalf("no setup at %d among %d", created, len(list))
	return opportunity.Candidate{}
}

func TestS6XAURealBarsPublishTheM5ConfirmedPullback(t *testing.T) {
	t.Parallel()
	list := s6Replay(t, loadFixture(t, s6Fixture), nil, nil)
	c := s6At(t, list, s6V6Created)
	if c.StrategyVersion != "v6" || c.Direction != market.Buy {
		t.Fatalf("version %s direction %s", c.StrategyVersion, c.Direction)
	}
	for _, want := range []string{"m5_qualified_impulse", "m5_bounded_pullback", "m5_continuation_trigger"} {
		if !evidenceHas(c, want) {
			t.Fatalf("missing %s: %v", want, c.Evidence)
		}
	}
	for _, banned := range []string{"m1_bounded_pullback", "m1_continuation_trigger", strategyutil.CandleConfirmationOptionalEvidence} {
		if evidenceHas(c, banned) {
			t.Fatalf("v6 reads no M1 and publishes no bare touch, got %s", banned)
		}
	}
	if float64(c.Invalidation.Price) >= c.Entry.Low {
		t.Fatalf("BUY stop %v must be below the band %+v", c.Invalidation.Price, c.Entry)
	}
	if risk := stopPips(c); risk > 40+1e-6 {
		t.Fatalf("scalp stop %.1f pips exceeds the 40-pip scalp cap", risk)
	}
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
}

// The mirror image of the market gives the mirror image of the setup (BUY becomes SELL, every price p becomes 8000-p).
func TestS6MirroredMarketGivesTheMirroredSetup(t *testing.T) {
	t.Parallel()
	buy := s6At(t, s6Replay(t, loadFixture(t, s6Fixture), nil, nil), s6V6Created)
	sell := s6At(t, s6Replay(t, s5Reflected(loadFixture(t, s6Fixture), s6Reflect), nil, nil), s6V6Created)
	near := func(a, b float64) bool { return math.Abs(a-b) <= 0.02 }
	if sell.Direction != market.Sell || !near(sell.Entry.Low, s6Reflect-buy.Entry.High) || !near(sell.Entry.High, s6Reflect-buy.Entry.Low) ||
		!near(float64(sell.Invalidation.Price), s6Reflect-float64(buy.Invalidation.Price)) {
		t.Fatalf("buy %+v stop %v, sell %+v stop %v", buy.Entry, buy.Invalidation.Price, sell.Entry, sell.Invalidation.Price)
	}
}

// Rollback (evaluation_timeframe: M1) is v5: the M1 touch of 17:02 is published again with the optional-confirmation marker and no M5-confirmed setup.
func TestS6RollbackRestoresVersionFive(t *testing.T) {
	t.Parallel()
	list := s6Replay(t, loadFixture(t, s6Fixture), map[string]any{"evaluation_timeframe": "M1"}, nil)
	c := s6At(t, list, s6V5Created)
	if c.Direction != market.Buy || !evidenceHas(c, "m1_bounded_pullback") || !evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence) {
		t.Fatalf("v5 touch: %v", c.Evidence)
	}
	for _, other := range list {
		if other.CreatedAt == s6V6Created {
			t.Fatal("the rollback does not publish the M5-confirmed setup")
		}
	}
}

// v6 counts its refusals on strategy_refused, including the M5 rule that stops a setup beyond the scalp book.
func TestS6RefusalsAreCounted(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	s6Replay(t, loadFixture(t, s6Fixture), nil, rec)
	_, counts := rec.Snapshot()
	got := map[string]int64{}
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Strategy == "impulse_pullback" {
			got[c.Reason] += c.Count
		}
	}
	for _, want := range []string{"no_impulse_pullback", "dealing_position_wrong_side"} {
		if got[want] == 0 {
			t.Fatalf("%s not counted: %v", want, got)
		}
	}
	if got["no_m1_or_m5_frames"] != 0 {
		t.Fatalf("every M5 bar had its frames: %v", got)
	}
}

// No look-ahead: cut after the bar that confirmed the setup it is identical; cut before that bar it does not exist.
func TestS6TruncatedHistoryIsIdentical(t *testing.T) {
	t.Parallel()
	cutAt := func(limit int64) *replaycapture.Capture {
		c := loadFixture(t, s6Fixture)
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
	full := s6At(t, s6Replay(t, loadFixture(t, s6Fixture), nil, nil), s6V6Created)
	same := s6At(t, s6Replay(t, cutAt(s6V6Created+300), nil, nil), s6V6Created)
	if same.ID != full.ID || same.Entry != full.Entry || same.Invalidation.Price != full.Invalidation.Price {
		t.Fatalf("cut at the setup's bar: %+v", same)
	}
	for _, c := range s6Replay(t, cutAt(s6V6Created), nil, nil) {
		if c.CreatedAt == s6V6Created {
			t.Fatal("a bar earlier the setup does not exist yet")
		}
	}
}
