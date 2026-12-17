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

func s3Replay(t *testing.T, capture *replaycapture.Capture, params map[string]any, rec *telemetry.Recorder) []opportunity.Candidate {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, id := range strategy.KnownIDs() {
		if id != "ifvg" {
			off = append(off, string(id))
		}
	}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
	opts.StrategyParameters = map[string]map[string]any{"ifvg": mechanismParams(t, capture, "ifvg", params)}
	result, err := memoReplay(doc, capture, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	var out []opportunity.Candidate
	for _, c := range result.Discovered {
		if string(c.Strategy) == "ifvg" {
			out = append(out, c)
		}
	}
	return out
}

// Real XAU bars (production Redis export, 30 Nov - 1 Dec 2026). The 1 Dec 06:00 SELL and 07:45 BUY are setups production traded (closed trades -1.00R and +2.18R); the 12:15 SELL is
// a 3-pip-wide inverted gap that v3 published with a band under the 30-pip minimum entry zone.
const (
	s3Fixture             = "testdata/break_retest_xau_2026-12-01.json"
	s3ConfirmedSell int64 = 1796104800 // 2026-12-01 06:00 UTC
	s3BareSell      int64 = 1796103600 // 2026-12-01 05:40 UTC, the bare first touch of the same gap v3 published
	s3ConfirmedBuy  int64 = 1796111100 // 2026-12-01 07:45 UTC
	s3WidenedSell   int64 = 1796127300 // 2026-12-01 12:15 UTC
	s3Reflect             = 8000.0
)

func s3ByTime(list []opportunity.Candidate) map[int64]opportunity.Candidate {
	out := map[int64]opportunity.Candidate{}
	for _, c := range list {
		out[c.CreatedAt] = c
	}
	return out
}

func s3Near(a, b float64) bool { return math.Abs(a-b) <= 0.02 }

// The shipped v4 publishes the two confirmed setups production traded, the 30-pip widened band, and no bare touch.
func TestS3XAURealBarsPublishConfirmedSetupsAndTheWidenedBand(t *testing.T) {
	t.Parallel()
	got := s3ByTime(s3Replay(t, loadFixture(t, s3Fixture), nil, nil))
	if len(got) != 3 {
		t.Fatalf("want the three confirmed setups, got %d: %v", len(got), got)
	}
	for _, at := range []int64{s3ConfirmedSell, s3ConfirmedBuy, s3WidenedSell} {
		c, ok := got[at]
		if !ok {
			t.Fatalf("missing the setup at %d", at)
		}
		if c.StrategyVersion != "v5" || !evidenceHas(c, "m5_ifvg_rejection_confirmed") || evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence) {
			t.Fatalf("%d: version %s evidence %v", at, c.StrategyVersion, c.Evidence)
		}
		if err := c.Validate(); err != nil {
			t.Fatal(err)
		}
	}
	if _, bare := got[s3BareSell]; bare {
		t.Fatal("a bare first touch must not publish")
	}
	w := got[s3WidenedSell]
	if !evidenceHas(w, strategyutil.EntryBandWidenedEvidence) || w.Direction != market.Sell {
		t.Fatalf("widened setup: %+v", w.Evidence)
	}
	if width := (w.Entry.High - w.Entry.Low) / xauPip; width < 30-1e-6 || width > 30.5 {
		t.Fatalf("entry %.1f pips, want the 30-pip minimum", width)
	}
	if stop := float64(w.Invalidation.Price); stop <= w.Entry.High {
		t.Fatalf("SELL stop %.2f must be beyond the widened band %+v", stop, w.Entry)
	}
	if risk := stopPips(w); risk > 70+1e-6 || risk < 50-1e-6 && !evidenceHas(w, strategyutil.StopBudgetFloorEvidence) {
		t.Fatalf("stop %.1f pips: at most 70, and under 50 must be marked floor", risk)
	}
}

// The mirror image of the market gives the mirror image of every setup (SELL becomes BUY, price p becomes 8000-p).
func TestS3MirroredMarketGivesTheMirroredSetups(t *testing.T) {
	t.Parallel()
	sell := s3ByTime(s3Replay(t, loadFixture(t, s3Fixture), nil, nil))
	buy := s3ByTime(s3Replay(t, s5Reflected(loadFixture(t, s3Fixture), s3Reflect), nil, nil))
	if len(sell) != 3 || len(buy) != 3 {
		t.Fatalf("%d and %d setups", len(sell), len(buy))
	}
	for at, o := range sell {
		m, ok := buy[at]
		if !ok || m.Direction == o.Direction || !s3Near(m.Entry.Low, s3Reflect-o.Entry.High) || !s3Near(m.Entry.High, s3Reflect-o.Entry.Low) ||
			!s3Near(float64(m.Invalidation.Price), s3Reflect-float64(o.Invalidation.Price)) {
			t.Fatalf("%d: original %+v stop %v, mirror %+v stop %v", at, o.Entry, o.Invalidation.Price, m.Entry, m.Invalidation.Price)
		}
	}
}

// Rollback (require_confirmation false, widen_to_minimum_zone false, structure_timeframes [M5]) is v3: the bare first touch publishes with the optional-confirmation marker, the
// widened-band setup keeps its thin band and the engine refuses it.
func TestS3RollbackRestoresVersionThree(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	rollback := map[string]any{"require_confirmation": false, "widen_to_minimum_zone": false, "structure_timeframes": []any{"M5"}}
	got := s3ByTime(s3Replay(t, loadFixture(t, s3Fixture), rollback, rec))
	bare, ok := got[s3BareSell]
	if !ok || !evidenceHas(bare, strategyutil.CandleConfirmationOptionalEvidence) {
		t.Fatalf("the bare first touch publishes again: %+v", got)
	}
	if _, widened := got[s3WidenedSell]; widened {
		t.Fatal("without widening the 3-pip band is refused by the engine")
	}
	_, counts := rec.Snapshot()
	var thin int64
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Reason == "entry_zone_below_minimum_width" {
			thin += c.Count
		}
	}
	if thin == 0 {
		t.Fatal("the thin-zone refusal of the engine is the defect the widening fixes")
	}
}

// New refusals are counted by the strategy, on the frame the gap lives on.
func TestS3RefusalsAreCounted(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	s3Replay(t, loadFixture(t, s3Fixture), nil, rec)
	_, counts := rec.Snapshot()
	got := map[string]int64{}
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Strategy == "ifvg" {
			got[c.Timeframe+"/"+c.Reason] += c.Count
		}
	}
	for _, want := range []string{"M5/confirmation_window_expired", "M5/retest_closed_through", "M5/risk_exceeds_execution_envelope", "M15/m5_atr_unavailable"} {
		if got[want] == 0 {
			t.Fatalf("%s not counted: %v", want, got)
		}
	}
}

// No look-ahead: cut after the bar that created a setup it is identical; cut before that bar it does not exist.
func TestS3TruncatedHistoryIsIdentical(t *testing.T) {
	t.Parallel()
	cutAt := func(limit int64) *replaycapture.Capture {
		c := loadFixture(t, s3Fixture)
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
	full := s3ByTime(s3Replay(t, loadFixture(t, s3Fixture), nil, nil))[s3ConfirmedBuy]
	same, ok := s3ByTime(s3Replay(t, cutAt(s3ConfirmedBuy+300), nil, nil))[s3ConfirmedBuy]
	if !ok || same.ID != full.ID || same.Entry != full.Entry || same.Invalidation.Price != full.Invalidation.Price {
		t.Fatalf("cut at the setup's bar: %+v", same)
	}
	if _, early := s3ByTime(s3Replay(t, cutAt(s3ConfirmedBuy), nil, nil))[s3ConfirmedBuy]; early {
		t.Fatal("a bar earlier the setup does not exist yet")
	}
}

// Real GBPJPY bars (production Redis export, trimmed 2 Dec 2026): an M15 inverted gap retested and rejected on M5. v4 publishes it on the M15 frame with the gap as the structure the
// engine withdraws it on; the rollback (structure_timeframes [M5]) never sees the M15 gap.
const (
	s3FXFixture       = "testdata/ifvg_gbpjpy_2026-12-02.json"
	s3FXSell    int64 = 1796218200 // 2026-12-02 13:30 UTC
	s3FXReflect       = 420.0
)

func s3FXOnly(t *testing.T, capture *replaycapture.Capture, params map[string]any) opportunity.Candidate {
	t.Helper()
	c, ok := s3ByTime(s3Replay(t, capture, params, nil))[s3FXSell]
	if !ok {
		t.Fatal("the 2 Dec 13:30 M15 setup is not published")
	}
	return c
}

func TestS3M15GapIsPublishedOnItsFrame(t *testing.T) {
	t.Parallel()
	c := s3FXOnly(t, loadFixture(t, s3FXFixture), nil)
	if c.Direction != market.Sell || c.StructureTimeframe != market.M15 || c.Structure == nil || c.Structure.Timeframe != market.M15 || !evidenceHas(c, "structure_tf_m15") {
		t.Fatalf("direction %s frame %q structure %+v evidence %v", c.Direction, c.StructureTimeframe, c.Structure, c.Evidence)
	}
	if !evidenceHas(c, "m5_ifvg_rejection_confirmed") || evidenceHas(c, strategyutil.CandleConfirmationOptionalEvidence) {
		t.Fatalf("a confirmed retest only: %v", c.Evidence)
	}
	if !(c.Structure.Low < c.Structure.High) || float64(c.Invalidation.Price) <= c.Entry.High {
		t.Fatalf("SELL stop %v must be beyond the band %+v, structure %+v", c.Invalidation.Price, c.Entry, c.Structure)
	}
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
}

func TestS3M15MirrorAndRollback(t *testing.T) {
	t.Parallel()
	sell := s3FXOnly(t, loadFixture(t, s3FXFixture), nil)
	buy := s3FXOnly(t, s5Reflected(loadFixture(t, s3FXFixture), s3FXReflect), nil)
	if buy.Direction != market.Buy || buy.StructureTimeframe != market.M15 || math.Abs(buy.Entry.Low-(s3FXReflect-sell.Entry.High)) > 1e-6 || math.Abs(buy.Entry.High-(s3FXReflect-sell.Entry.Low)) > 1e-6 ||
		math.Abs(float64(buy.Invalidation.Price)-(s3FXReflect-float64(sell.Invalidation.Price))) > 1e-6 {
		t.Fatalf("sell %+v stop %v, buy %+v stop %v", sell.Entry, sell.Invalidation.Price, buy.Entry, buy.Invalidation.Price)
	}
	rollback := map[string]any{"require_confirmation": false, "widen_to_minimum_zone": false, "structure_timeframes": []any{"M5"}}
	for _, c := range s3Replay(t, loadFixture(t, s3FXFixture), rollback, nil) {
		if c.CreatedAt == s3FXSell && c.StructureTimeframe == market.M15 {
			t.Fatal("the rollback reads M5 gaps only")
		}
	}
}
