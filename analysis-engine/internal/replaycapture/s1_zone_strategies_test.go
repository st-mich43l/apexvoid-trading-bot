package replaycapture_test

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

const s1Fixture = "testdata/s1_zone_strategies_xau_2026-11-26.json"

var s1Strategies = []string{"supply", "demand", "order_block", "fvg"}

// s1Replay replays the capture with only the four S1 strategies on. params overrides keys of those four (the documented rollback, for example).
func s1Replay(t *testing.T, capture *replaycapture.Capture, params map[string]any, rec *telemetry.Recorder) []opportunity.Candidate {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	keep := map[string]bool{}
	for _, id := range s1Strategies {
		keep[id] = true
	}
	var off []string
	for _, id := range []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest"} {
		off = append(off, id)
	}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
	opts.StrategyParameters = map[string]map[string]any{}
	for _, id := range s1Strategies {
		opts.StrategyParameters[id] = mechanismParams(t, capture, id, params)
	}
	result, err := memoReplay(doc, capture, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	var out []opportunity.Candidate
	for _, c := range result.Discovered {
		if keep[string(c.Strategy)] {
			out = append(out, c)
		}
	}
	return out
}

type s1Key struct {
	strategy, direction string
	createdAt           int64
	low, high, stop     float64
}

// The full production envelope on this fixture admits both directions on both
// origin frames. The older S1 mechanism tests below use a narrower stop cap.
func TestSDR1ConfirmedOrigins(t *testing.T) {
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	result, err := replaycapture.Replay(doc, loadFixture(t, s1Fixture), market.M5, replaycapture.Options{})
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"supply", "demand"} {
		seen := map[market.Timeframe]bool{}
		for _, c := range result.Discovered {
			if string(c.Strategy) != id {
				continue
			}
			if c.Reaction == nil || c.ZoneID == "" || c.Reaction.ZoneID != c.ZoneID || c.ObservedTimeframe != market.M5 ||
				c.Structure == nil || c.Structure.Timeframe != c.StructureTimeframe || c.ExpiresAt <= c.CreatedAt ||
				!evidenceHas(c, id+"_zone_confirmed") || !evidenceHas(c, "m5_"+id+"_zone_rejection_confirmed") {
				t.Fatalf("%s has inconsistent zone, reaction or expiry", c.ID)
			}
			seen[c.StructureTimeframe] = true
		}
		if len(seen) != 2 || !seen[market.M15] || !seen[market.H1] {
			t.Errorf("%s origins on real XAU bars: %v", id, seen)
		}
	}
}

func s1KeyOf(c opportunity.Candidate) s1Key {
	return s1Key{string(c.Strategy), string(c.Direction), c.CreatedAt, c.Entry.Low, c.Entry.High, float64(c.Invalidation.Price)}
}

func s1Index(list []opportunity.Candidate) map[s1Key]opportunity.Candidate {
	out := map[s1Key]opportunity.Candidate{}
	for _, c := range list {
		out[s1KeyOf(c)] = c
	}
	return out
}

func s1Frame(c opportunity.Candidate) market.Timeframe {
	if c.StructureTimeframe != "" {
		return c.StructureTimeframe
	}
	if c.Structure != nil {
		return c.Structure.Timeframe
	}
	return ""
}

func s1Find(list []opportunity.Candidate, strategy string, dir market.Direction, frame market.Timeframe) []opportunity.Candidate {
	var out []opportunity.Candidate
	for _, c := range list {
		if string(c.Strategy) == strategy && c.Direction == dir && s1Frame(c) == frame {
			out = append(out, c)
		}
	}
	return out
}

// Real XAU bars, 24-26 Nov 2026 (production Redis export). The new versions publish zones found on M5 on their own bars, SELL and BUY alike, each on a confirmed
// reaction: never a bare touch, the stop inside the 50-70 pip envelope, the entry band at least the 30-pip XAU minimum, the whole structure on M5 around the band.
func TestS1XAURealBarsPublishConfirmedM5Structure(t *testing.T) {
	t.Parallel()
	got := s1Replay(t, loadFixture(t, s1Fixture), nil, nil)
	buy := s1Find(got, "order_block", market.Buy, market.M5) // 24 Nov 12:15 UTC
	if len(buy) == 0 {
		t.Fatal("the M5 order block must still publish")
	}
	m5 := 0
	for _, c := range got {
		if c.Strategy == "supply" || c.Strategy == "demand" {
			if c.Structure == nil || c.Structure.Timeframe != c.StructureTimeframe ||
				(c.StructureTimeframe != market.M15 && c.StructureTimeframe != market.H1) ||
				c.ObservedTimeframe != market.M5 || c.Reaction == nil || !evidenceHas(c, "m5_"+string(c.Strategy)+"_zone_rejection_confirmed") {
				t.Fatalf("%s: wrong structural or confirmation evidence for %s", c.Strategy, c.ID)
			}
		}
		if evidenceHas(c, "candle_confirmation_optional") {
			t.Fatalf("%s %s at %d is a bare touch: v13/v15 never publish one", c.Strategy, c.Direction, c.CreatedAt)
		}
		stop := (c.Entry.High - float64(c.Invalidation.Price)) / xauPip
		band := (c.Entry.High - c.Entry.Low) / xauPip
		if c.Direction == market.Sell {
			stop = (float64(c.Invalidation.Price) - c.Entry.Low) / xauPip
		}
		if stop < 50-1e-6 || stop > 70+1e-6 || band < 30-1e-6 {
			t.Errorf("%s %s at %d: stop %.1f pips (50-70) band %.1f pips (>=30)", c.Strategy, c.Direction, c.CreatedAt, stop, band)
		}
		if s1Frame(c) == market.M5 {
			m5++
			if c.Structure == nil || c.Structure.Low > c.Entry.Low+1e-9 || c.Structure.High < c.Entry.High-1e-9 {
				t.Errorf("%s at %d: the M5 structure must contain the entry band: %+v", c.Strategy, c.CreatedAt, c.Structure)
			}
		}
	}
	if m5 < 2 {
		t.Fatalf("the real bars hold several M5 setups, got %d", m5)
	}
	if len(s1Find(got, "fvg", market.Sell, market.M15)) == 0 {
		t.Fatalf("the M15 fair value gap SELL of 26 Nov 11:20 keeps publishing on its own frame")
	}
	if len(s1Find(got, "order_block", market.Sell, market.M15)) == 0 {
		t.Fatalf("the M15 order block SELL of 26 Nov 12:10 keeps publishing on its own frame")
	}
}

// Rollback: require_confirmation false and structure_timeframes [M15, H1]. No M5 structure, bare touches come back, and every M15/H1 setup of the shipped version
// is published unchanged (same entry, stop and time; ids differ because the version is part of them).
func TestS1RollbackRestoresThePreviousBehaviour(t *testing.T) {
	t.Parallel()
	rollback := s1Replay(t, loadFixture(t, s1Fixture), map[string]any{"require_confirmation": false, "structure_timeframes": []string{"M15", "H1"}}, nil)
	shipped := s1Replay(t, loadFixture(t, s1Fixture), nil, nil)
	bare := 0
	for _, c := range rollback {
		if s1Frame(c) == market.M5 {
			t.Fatalf("the rollback has no M5 structure: %s at %d", c.Strategy, c.CreatedAt)
		}
		if evidenceHas(c, "candle_confirmation_optional") {
			bare++
		}
	}
	if bare == 0 {
		t.Fatalf("with require_confirmation false the bare touches are back")
	}
	index := s1Index(rollback)
	for _, c := range shipped {
		if s1Frame(c) == market.M5 {
			continue
		}
		if _, ok := index[s1KeyOf(c)]; !ok {
			t.Errorf("%s %s at %d (%s) published by the shipped version is missing from the rollback", c.Strategy, c.Direction, c.CreatedAt, s1Frame(c))
		}
	}
}

// No look-ahead: cutting every frame at 26 Nov 00:00 UTC leaves each setup created before it identical.
func TestS1TruncatedHistoryIsIdentical(t *testing.T) {
	t.Parallel()
	const cutAt int64 = 1795651200 // 2026-11-26 00:00:00 UTC
	cut := loadFixture(t, s1Fixture)
	for tf, rows := range cut.Timeframes {
		var kept [][]float64
		for _, r := range rows {
			if int64(r[0]) < cutAt {
				kept = append(kept, r)
			}
		}
		cut.Timeframes[tf] = kept
	}
	full, part := s1Replay(t, loadFixture(t, s1Fixture), nil, nil), s1Replay(t, cut, nil, nil)
	fullIndex, partIndex := s1Index(full), s1Index(part)
	earlier := 0
	for _, c := range full {
		if c.CreatedAt < cutAt {
			earlier++
			if p, ok := partIndex[s1KeyOf(c)]; !ok || p.ID != c.ID {
				t.Errorf("%s %s at %d changed by the cut", c.Strategy, c.Direction, c.CreatedAt)
			}
		}
	}
	for _, c := range part {
		if _, ok := fullIndex[s1KeyOf(c)]; !ok {
			t.Errorf("the cut history published %s %s at %d that the full history did not", c.Strategy, c.Direction, c.CreatedAt)
		}
	}
	if earlier < 5 || len(part) != earlier {
		t.Fatalf("the cut keeps exactly the earlier setups: %d of %d", len(part), earlier)
	}
}

// strategy_refused carries the structure frame and every reason, including the new duplicate_thesis, on the M5 frame.
func TestS1RefusalCountersCarryTheM5Frame(t *testing.T) {
	t.Parallel()
	rec := telemetry.NewRecorder()
	s1Replay(t, loadFixture(t, s1Fixture), nil, rec)
	_, counts := rec.Snapshot()
	seen := map[string]bool{}
	for _, c := range counts {
		if c.Counter == string(telemetry.CounterStrategyRefused) && c.Timeframe == "M5" {
			if c.Strategy == "supply" || c.Strategy == "demand" {
				t.Fatalf("%s evaluated an independent M5 zone", c.Strategy)
			}
			seen[c.Strategy+"/"+c.Reason] = true
		}
	}
	for _, want := range []string{"fvg/no_rejection", "fvg/duplicate_thesis", "order_block/duplicate_thesis"} {
		if !seen[want] {
			t.Errorf("strategy_refused{strategy/reason=%s, structure_timeframe=M5} is missing: %v", want, seen)
		}
	}
}
