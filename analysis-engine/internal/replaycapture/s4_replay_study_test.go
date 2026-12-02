package replaycapture_test

// S4 replay study (Break & Retest v5: the retest band widened to the instrument's minimum entry zone). Skipped unless S4_STUDY_OUT is set:
//
//	S4_STUDY_CAPTURES=/dir/with/capture_<SYMBOL>.json S4_STUDY_OUT=/dir/out S4_STUDY_VARIANT=after go test ./internal/replaycapture -run TestS4ReplayStudy -v
//
// S4_STUDY_VARIANT: "after" is the shipped configuration, "before" is the documented rollback (widen_to_minimum_zone: false). Run against the commit before S4 with
// the variant "before" to prove the rollback identical to the previous version (the key it does not know is ignored). Each run writes <out>/<variant>_<symbol>.json:
// every discovered candidate and every strategy_refused count of break_retest.

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

func TestS4ReplayStudy(t *testing.T) {
	out := os.Getenv("S4_STUDY_OUT")
	if out == "" {
		t.Skip("S4_STUDY_OUT not set")
	}
	dir, variant := os.Getenv("S4_STUDY_CAPTURES"), os.Getenv("S4_STUDY_VARIANT")
	if dir == "" || variant == "" {
		t.Fatal("S4_STUDY_CAPTURES and S4_STUDY_VARIANT are required")
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		t.Fatal(err)
	}
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var params map[string]map[string]any
	switch variant {
	case "after":
	case "before":
		params = map[string]map[string]any{"break_retest": {"widen_to_minimum_zone": false}}
	default:
		t.Fatalf("unknown variant %q", variant)
	}
	var off []string
	for _, id := range strategy.KnownIDs() {
		if id != "break_retest" {
			off = append(off, string(id))
		}
	}
	matches, _ := filepath.Glob(filepath.Join(dir, "capture_*.json"))
	if len(matches) == 0 {
		t.Fatalf("no captures in %s", dir)
	}
	for _, path := range matches {
		capture, err := replaycapture.Load(path)
		if err != nil {
			t.Fatal(err)
		}
		rec := telemetry.NewRecorder()
		opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec, StrategyParameters: params}
		result, err := replaycapture.Replay(doc, capture, market.M5, opts)
		if err != nil {
			t.Fatalf("%s: %v", capture.Symbol, err)
		}
		var candidates []s4StudyCandidate
		for _, c := range result.Discovered {
			s := s4StudyCandidate{
				ID: c.ID, Strategy: string(c.Strategy), Version: c.StrategyVersion, Direction: string(c.Direction), CreatedAt: c.CreatedAt, ExpiresAt: c.ExpiresAt,
				EntryLow: c.Entry.Low, EntryHigh: c.Entry.High, Stop: float64(c.Invalidation.Price), Structure: string(c.StructureTimeframe),
			}
			if c.Structure != nil {
				s.StructLow, s.StructHi = c.Structure.Low, c.Structure.High
			}
			if len(c.Targets) > 0 {
				s.Target = float64(c.Targets[0].Price.Price)
			}
			for _, e := range c.Evidence {
				s.Evidence = append(s.Evidence, e.Code)
			}
			candidates = append(candidates, s)
		}
		var refusals []s4StudyRefusal
		_, counts := rec.Snapshot()
		for _, c := range counts {
			if c.Counter == string(telemetry.CounterStrategyRefused) {
				refusals = append(refusals, s4StudyRefusal{Strategy: c.Strategy, Frame: c.Timeframe, Reason: c.Reason, Count: c.Count})
			}
		}
		raw, err := json.Marshal(map[string]any{"symbol": string(capture.Symbol), "variant": variant, "candidates": candidates, "refusals": refusals})
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(out, variant+"_"+string(capture.Symbol)+".json"), raw, 0o644); err != nil {
			t.Fatal(err)
		}
		t.Logf("%s %s: %d candidates", capture.Symbol, variant, len(candidates))
	}
}

type s4StudyCandidate struct {
	ID        string   `json:"id"`
	Strategy  string   `json:"strategy"`
	Version   string   `json:"version"`
	Direction string   `json:"direction"`
	CreatedAt int64    `json:"created_at"`
	ExpiresAt int64    `json:"expires_at"`
	EntryLow  float64  `json:"entry_low"`
	EntryHigh float64  `json:"entry_high"`
	Stop      float64  `json:"stop"`
	Target    float64  `json:"target"`
	Structure string   `json:"structure_tf"`
	StructLow float64  `json:"structure_low"`
	StructHi  float64  `json:"structure_high"`
	Evidence  []string `json:"evidence"`
}

type s4StudyRefusal struct {
	Strategy string `json:"strategy"`
	Frame    string `json:"frame"`
	Reason   string `json:"reason"`
	Count    int64  `json:"count"`
}
