package replaycapture_test

import (
	"encoding/json"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
)

// The feed delivers M30, H4 and D1 only since PR-SW1, for the swing plan. Every other strategy's opportunity (geometry, higher-timeframe bias, confluence stars) must be
// byte-identical with and without them.
func TestSwingFramesDoNotChangeOtherStrategies(t *testing.T) {
	t.Parallel()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	run := func(swingFrames bool) map[string]string {
		s := buySetup(setupPublished)
		full := s.m5()
		s.m5From, s.m30From = 0, 0
		c := s.capture()
		c.Timeframes["M5"] = full[max(0, len(full)-1500):]
		c.Timeframes["M15"] = aggregateRows(full, 900)
		c.Timeframes["H1"] = aggregateRows(full, 3600)
		if !swingFrames {
			delete(c.Timeframes, "M30")
			delete(c.Timeframes, "H4")
			delete(c.Timeframes, "D1")
		}
		res, err := memoReplay(doc, c, market.M5, replaycapture.Options{DisabledStrategies: []string{"htf_swing"}})
		if err != nil {
			t.Fatal(err)
		}
		out := map[string]string{}
		for _, candidate := range res.Discovered {
			raw, err := json.Marshal(candidate)
			if err != nil {
				t.Fatal(err)
			}
			out[candidate.ID] = string(raw)
		}
		return out
	}
	with, without := run(true), run(false)
	if len(without) == 0 {
		t.Fatal("the capture produced no intraday opportunity: the comparison would prove nothing")
	}
	if len(with) != len(without) {
		t.Fatalf("opportunities: %d with the swing frames, %d without", len(with), len(without))
	}
	for id, want := range without {
		if with[id] != want {
			t.Fatalf("opportunity %s differs\n with:    %s\n without: %s", id, with[id], want)
		}
	}
}
