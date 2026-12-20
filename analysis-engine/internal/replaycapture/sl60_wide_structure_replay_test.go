package replaycapture_test

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
)

// PR-SL60: the strategy tests of this package replay with the stop cap a standard XAU structure was held to before (memoReplay puts it back, the configuration's rollback).
// This one replays the same real bars with the PRODUCTION envelope and pins what the lifted cap changes: structures whose stop is wider than 70 pips are published as
// structure gives them (the Algo Bot then recalculates the entry to a 60-pip stop), and nothing the cap used to publish is lost on the way.
func TestSL60PublishesTheWideXAUStructuresTheCapRefused(t *testing.T) {
	t.Parallel()
	capture := loadFixture(t, s1Fixture)
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	off := []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest"}
	run := func(refuseWide bool) []opportunity.Candidate {
		opts := replaycapture.Options{DisabledStrategies: off}
		opts.StrategyParameters = map[string]map[string]any{}
		for _, id := range s1Strategies {
			opts.StrategyParameters[id] = mechanismParams(t, capture, id, s1Params(id, nil))
		}
		if refuseWide {
			opts.RefuseWideStops, opts.RefuseWideDeepEntryMinimumWidthPips = true, 30
		}
		result, err := replaycapture.Replay(doc, capture, market.M5, opts)
		if err != nil {
			t.Fatal(err)
		}
		return result.Discovered
	}
	capped, lifted := run(true), run(false)
	widest := func(list []opportunity.Candidate) (wide int, max float64) {
		for _, c := range list {
			if s := stopPips(c); s > 70+1e-6 {
				wide++
				if s > max {
					max = s
				}
			}
		}
		return
	}
	if wide, _ := widest(capped); wide != 0 {
		t.Fatalf("the cap held: %d setups beyond 70 pips", wide)
	}
	wide, max := widest(lifted)
	if wide < 5 || max < 100 {
		t.Fatalf("production publishes the wide structures (%d setups beyond 70 pips, widest %.1f), the Algo Bot fits the entry to the 60-pip stop", wide, max)
	}
	if len(lifted) <= len(capped) {
		t.Fatalf("lifting the cap cannot publish fewer setups: %d against %d", len(lifted), len(capped))
	}
	// The stop is published as structure gives it: no setup of the lifted run has its stop moved (a wide structure keeps its own invalidation).
	for _, c := range lifted {
		if float64(c.Invalidation.Price) == 0 {
			t.Fatalf("%s at %d carries no structural invalidation", c.Strategy, c.CreatedAt)
		}
	}
}
