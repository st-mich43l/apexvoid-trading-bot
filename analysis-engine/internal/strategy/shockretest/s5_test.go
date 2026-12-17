package shockretest_test

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/shockretest"
)

const fixture = "../../replaycapture/testdata/shock_retest_xau_2026-12-01.json"

func xauParams(t *testing.T, overrides map[string]any) map[string]any {
	t.Helper()
	doc, err := config.ResolveDocument("../../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	settings, err := engine.LoadSettings(doc, market.M5, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := engine.ApplyInstrument(&settings, doc, "XAU"); err != nil {
		t.Fatal(err)
	}
	// These tests pin the detector under the stop cap a standard XAU structure was held to before PR-SL60 (a structural stop wider than 70 pips is refused, a wide band is cut to
	// 30 pips). Production lifts that cap (stop_envelope.refuse_wide: false; sl60_wide_structure_test.go in package engine pins that) and keeps this one as its rollback.
	engine.WithRefusedWideStops(&settings, 30)
	for _, s := range settings.Strategies {
		if s.ID == shockretest.ID {
			p := map[string]any{}
			for k, v := range s.Parameters {
				p[k] = v
			}
			// These tests are about the S5 mechanisms (frames, widening, mirroring), not the stop buffer, so they keep v3's buffer: max(5 pips, 0.10 ATR) is
			// 5 x the 1-pip calibrated XAU spread and 0.10 ATR. The v4 formula is tested in noise_test.go.
			p["stop_buffer_atr"], p["stop_buffer_spread_multiple"] = 0.10, 5.0
			for k, v := range overrides {
				p[k] = v
			}
			return p
		}
	}
	t.Fatal("shock_retest is not configured")
	return nil
}

type series struct {
	m5     []market.Candle
	frames map[market.Timeframe][]market.Candle
}

func load(t *testing.T) series {
	t.Helper()
	capture, err := replaycapture.Load(fixture)
	if err != nil {
		t.Fatal(err)
	}
	s := series{frames: map[market.Timeframe][]market.Candle{}}
	if s.m5, err = capture.Candles(market.M5); err != nil {
		t.Fatal(err)
	}
	for _, tf := range []market.Timeframe{market.M15, market.H1} {
		if s.frames[tf], err = capture.Candles(tf); err != nil {
			t.Fatal(err)
		}
	}
	return s
}

const xauPip = 0.1

func detectAt(t *testing.T, params map[string]any, in series, asOf int) shockretest.Analysis {
	t.Helper()
	cfg, err := shockretest.ParseConfig(params)
	if err != nil {
		t.Fatal(err)
	}
	return shockretest.DetectAsOf(cfg, shockretest.Input{M5: in.m5[:asOf+1], Frames: in.frames}, asOf)
}

func only(t *testing.T, a shockretest.Analysis, dir market.Direction, frame market.Timeframe, confirmedAt int64) shockretest.Setup {
	t.Helper()
	var found []shockretest.Setup
	for _, s := range a.Setups {
		if s.Direction == dir && s.Frame == frame && s.ConfirmedAt == confirmedAt {
			found = append(found, s)
		}
	}
	if len(found) != 1 {
		t.Fatalf("want one %s %s setup confirmed at %d, got %d of %d setups", dir, frame, confirmedAt, len(found), len(a.Setups))
	}
	return found[0]
}

func reflectSeries(in series, k float64) series {
	flip := func(c []market.Candle) []market.Candle {
		out := make([]market.Candle, len(c))
		for i, x := range c {
			out[i] = market.Candle{Time: x.Time, Open: k - x.Open, High: k - x.Low, Low: k - x.High, Close: k - x.Close, Volume: x.Volume}
		}
		return out
	}
	out := series{m5: flip(in.m5), frames: map[market.Timeframe][]market.Candle{}}
	for tf, c := range in.frames {
		out.frames[tf] = flip(c)
	}
	return out
}

// Indexes and times of the real XAU setups of the fixture (production bars, 30 Nov - 1 Dec 2026).
const (
	m5SellAsOf, m5SellConfirmed = 182, int64(1796073000) // SELL found on M5, 30 Nov 21:10 UTC, retracement band 12 pips
	m15BuyAsOf, m15BuyConfirmed = 245, int64(1796095500) // BUY found on M15, 1 Dec 03:25 UTC, retracement band 29.5 pips
	dupM5AsOf, dupM5Confirmed   = 223, int64(1796088900) // SELL on M5, 1 Dec 01:35 UTC ...
	dupM15AsOf, dupM15Confirmed = 225, int64(1796089500) // ... and the same retest read on M15 at 01:45
)

// A shock found on M15 is read on the M15 frame (its own bars and ATR) and followed to its pullback on M5; the retracement band narrower than the 30-pip XAU minimum
// is widened on the distal edge to exactly the minimum, the stop only outward and beyond the widened band, the retracement band kept as the structure.
func TestAShockFoundOnM15IsFollowedOnM5AndItsBandWidenedToTheMinimum(t *testing.T) {
	in := load(t)
	s := only(t, detectAt(t, xauParams(t, nil), in, m15BuyAsOf), market.Buy, market.M15, m15BuyConfirmed)
	if !s.WidenedToMinimum || math.Abs((s.EntryHigh-s.EntryLow)/xauPip-30) > 0.05 || s.EntryHigh != s.RetracementHigh || s.RetracementLow <= s.EntryLow {
		t.Fatalf("widened band %.2f-%.2f retracement %.2f-%.2f", s.EntryLow, s.EntryHigh, s.RetracementLow, s.RetracementHigh)
	}
	if !(s.Stop < s.EntryLow) || (s.EntryHigh-s.Stop)/xauPip > 70 {
		t.Fatalf("the stop stays beyond the widened band and inside the 70-pip cap: %.2f", s.Stop)
	}
	if s.Target <= s.EntryHigh || (s.Target-s.EntryHigh) < (s.EntryHigh-s.Stop) {
		t.Fatalf("the target is judged on the final entry and keeps at least 1R: %.2f", s.Target)
	}
}

// The mirror image of the market gives the mirror image of every setup: SELL becomes BUY and every price p becomes 8000-p.
func TestMirroredMarketGivesMirroredSetups(t *testing.T) {
	in := load(t)
	mirrored := reflectSeries(in, 8000)
	for _, tc := range []struct {
		asOf  int
		dir   market.Direction
		frame market.Timeframe
		at    int64
	}{{m5SellAsOf, market.Sell, market.M5, m5SellConfirmed}, {m15BuyAsOf, market.Buy, market.M15, m15BuyConfirmed}} {
		a := only(t, detectAt(t, xauParams(t, nil), in, tc.asOf), tc.dir, tc.frame, tc.at)
		mirrorDir := market.Sell
		if tc.dir == market.Sell {
			mirrorDir = market.Buy
		}
		b := only(t, detectAt(t, xauParams(t, nil), mirrored, tc.asOf), mirrorDir, tc.frame, tc.at)
		near := func(x, y float64) bool { return math.Abs(x-y) < 0.02 }
		if !near(b.EntryLow, 8000-a.EntryHigh) || !near(b.EntryHigh, 8000-a.EntryLow) || !near(b.Stop, 8000-a.Stop) || !near(b.Target, 8000-a.Target) ||
			!near(b.RetracementLow, 8000-a.RetracementHigh) || b.WidenedToMinimum != a.WidenedToMinimum {
			t.Fatalf("%s %s: %+v vs mirrored %+v", tc.dir, tc.frame, a, b)
		}
	}
}

// The same retest read on M5 and on M15 is two readings of one thesis; and a band already at least 30 pips is not widened.
func TestAnAlreadyWideBandIsNotWidenedAndTheSameRetestIsFoundOnTwoFrames(t *testing.T) {
	in := load(t)
	m5 := only(t, detectAt(t, xauParams(t, nil), in, dupM5AsOf), market.Sell, market.M5, dupM5Confirmed)
	m15 := only(t, detectAt(t, xauParams(t, nil), in, dupM15AsOf), market.Sell, market.M15, dupM15Confirmed)
	if m5.WidenedToMinimum || m15.WidenedToMinimum || m5.EntryLow != m5.RetracementLow || (m5.EntryHigh-m5.EntryLow)/xauPip < 30 {
		t.Fatalf("a 35-pip band stays as it is: %+v", m5)
	}
	if m5.RetracementLow != m15.RetracementLow || m5.RetracementHigh != m15.RetracementHigh {
		t.Fatalf("the two frames read one retracement band: %+v %+v", m5, m15)
	}
}

// Rollback: widen_to_minimum_zone false and structure_timeframes [M5] is v2: the band is the 12-pip retracement band and nothing is found on M15 or H1.
func TestRollbackRestoresVersionTwo(t *testing.T) {
	in := load(t)
	rollback := map[string]any{"widen_to_minimum_zone": false, "structure_timeframes": []any{"M5"}}
	s := only(t, detectAt(t, xauParams(t, rollback), in, m5SellAsOf), market.Sell, market.M5, m5SellConfirmed)
	if s.WidenedToMinimum || s.EntryLow != s.RetracementLow || s.EntryHigh != s.RetracementHigh || (s.EntryHigh-s.EntryLow)/xauPip > 15 {
		t.Fatalf("v2's band: %+v", s)
	}
	for i := 150; i < len(in.m5); i++ {
		for _, setup := range detectAt(t, xauParams(t, rollback), in, i).Setups {
			if setup.Frame != market.M5 {
				t.Fatalf("no frame above M5 is read in the rollback: %+v", setup)
			}
		}
	}
}

// No look-ahead: the structure frames are taken as closed at the close of the last M5 bar, so bars that close later (or any M5 bar after asOf) change nothing.
func TestNothingAfterTheEvaluatedBarIsRead(t *testing.T) {
	in := load(t)
	params := xauParams(t, nil)
	for _, asOf := range []int{m5SellAsOf, dupM15AsOf, m15BuyAsOf} {
		full := detectAt(t, params, in, asOf)
		cut := series{m5: in.m5[:asOf+1], frames: map[market.Timeframe][]market.Candle{}}
		limit := in.m5[asOf].Time + 300
		for tf, c := range in.frames {
			minutes, _ := tf.Minutes()
			for _, bar := range c {
				if bar.Time+int64(minutes)*60 <= limit {
					cut.frames[tf] = append(cut.frames[tf], bar)
				}
			}
		}
		part := detectAt(t, params, cut, asOf)
		if len(full.Setups) != len(part.Setups) || len(full.Rejections) != len(part.Rejections) || full.Shocks != part.Shocks {
			t.Fatalf("asOf %d: full %d setups %d rejections, cut %d and %d", asOf, len(full.Setups), len(full.Rejections), len(part.Setups), len(part.Rejections))
		}
		for i := range full.Setups {
			if full.Setups[i] != part.Setups[i] {
				t.Fatalf("asOf %d: setup %d differs", asOf, i)
			}
		}
	}
}

func TestShockRetestStructureFramesAndWideningAreOptionalAndValidated(t *testing.T) {
	cfg, err := shockretest.ParseConfig(xauParams(t, nil))
	if err != nil || len(cfg.StructureTimeframes) != 3 || !cfg.WidenToMinimumZone || cfg.EntryMinimumWidthPips != 30 || !cfg.StopBudget.Active() {
		t.Fatalf("shipped: %v %+v", err, cfg)
	}
	p := xauParams(t, nil)
	delete(p, "structure_timeframes")
	delete(p, "widen_to_minimum_zone")
	if cfg, err = shockretest.ParseConfig(p); err != nil || len(cfg.StructureTimeframes) != 1 || cfg.StructureTimeframes[0] != market.M5 || cfg.WidenToMinimumZone {
		t.Fatalf("absent keys are v2: %v %+v", err, cfg)
	}
	for name, o := range map[string]map[string]any{
		"M1":               {"structure_timeframes": []any{"M1"}},
		"H4":               {"structure_timeframes": []any{"M5", "H4"}},
		"empty":            {"structure_timeframes": []any{}},
		"not a boolean":    {"widen_to_minimum_zone": "yes"},
		"negative minimum": {"entry_zone_minimum_width_pips": -1.0},
	} {
		if _, err := shockretest.ParseConfig(xauParams(t, o)); err == nil {
			t.Errorf("%s was accepted", name)
		}
	}
}
