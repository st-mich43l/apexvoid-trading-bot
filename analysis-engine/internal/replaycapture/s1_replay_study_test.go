package replaycapture_test

// S1 replay study (supply, demand, order block, FVG on a confirmed reaction, with M5 structure). Skipped unless S1_STUDY_OUT is set:
//
//	S1_STUDY_CAPTURES=/dir/with/capture_<SYMBOL>.json S1_STUDY_OUT=/dir/out S1_STUDY_VARIANT=after go test ./internal/replaycapture -run TestS1ReplayStudy -v
//
// S1_STUDY_VARIANT picks the parameters of the four strategies for this replay only: "after" is the shipped configuration, "before" is the documented rollback
// (require_confirmation: false, structure_timeframes: [M15, H1]) and "m15h1" keeps confirmation required with the previous frames (isolates the M5 effect).
// Run against the commit before S1 with the same variant name, "before" there is the previous behaviour (the keys it does not know are ignored), which is how
// the rollback is proved byte-identical. Each run writes <out>/<variant>_<symbol>.json: every discovered candidate and every strategy_refused count.

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

type studyCandidate struct {
	ID        string   `json:"id"`
	Strategy  string   `json:"strategy"`
	Version   string   `json:"version"`
	Direction string   `json:"direction"`
	CreatedAt int64    `json:"created_at"`
	ExpiresAt int64    `json:"expires_at"`
	EntryLow  float64  `json:"entry_low"`
	EntryHigh float64  `json:"entry_high"`
	Stop      float64  `json:"stop"`
	Structure string   `json:"structure_tf"`
	StructLow float64  `json:"structure_low"`
	StructHi  float64  `json:"structure_high"`
	Touch     bool     `json:"bare_touch"`
	Evidence  []string `json:"evidence"`
}

type studyRefusal struct {
	Strategy string `json:"strategy"`
	Frame    string `json:"frame"`
	Reason   string `json:"reason"`
	Count    int64  `json:"count"`
}

func TestS1ReplayStudy(t *testing.T) {
	out := os.Getenv("S1_STUDY_OUT")
	if out == "" {
		t.Skip("S1_STUDY_OUT not set")
	}
	dir, variant := os.Getenv("S1_STUDY_CAPTURES"), os.Getenv("S1_STUDY_VARIANT")
	if dir == "" || variant == "" {
		t.Fatal("S1_STUDY_CAPTURES and S1_STUDY_VARIANT are required")
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		t.Fatal(err)
	}
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	four := []string{"supply", "demand", "order_block", "fvg"}
	params := map[string]map[string]any{}
	for _, id := range four {
		switch variant {
		case "after":
		case "before":
			params[id] = map[string]any{"require_confirmation": false, "structure_timeframes": []string{"M15", "H1"}}
		case "m15h1":
			params[id] = map[string]any{"structure_timeframes": []string{"M15", "H1"}}
		default:
			t.Fatalf("unknown variant %q", variant)
		}
	}
	off := []string{}
	for _, id := range []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest"} {
		off = append(off, id)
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
		opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec}
		if len(params) > 0 {
			opts.StrategyParameters = params
		}
		result, err := replaycapture.Replay(doc, capture, market.M5, opts)
		if err != nil {
			t.Fatalf("%s: %v", capture.Symbol, err)
		}
		var candidates []studyCandidate
		for _, c := range result.Discovered {
			s := studyCandidate{
				ID: c.ID, Strategy: string(c.Strategy), Version: c.StrategyVersion, Direction: string(c.Direction), CreatedAt: c.CreatedAt, ExpiresAt: c.ExpiresAt,
				EntryLow: c.Entry.Low, EntryHigh: c.Entry.High, Stop: float64(c.Invalidation.Price), Structure: string(c.StructureTimeframe),
			}
			if c.Structure != nil {
				s.StructLow, s.StructHi = c.Structure.Low, c.Structure.High
				if s.Structure == "" {
					s.Structure = string(c.Structure.Timeframe)
				}
			}
			for _, e := range c.Evidence {
				s.Evidence = append(s.Evidence, e.Code)
				if e.Code == "candle_confirmation_optional" {
					s.Touch = true
				}
			}
			candidates = append(candidates, s)
		}
		var refusals []studyRefusal
		_, counts := rec.Snapshot()
		for _, c := range counts {
			if c.Counter == string(telemetry.CounterStrategyRefused) {
				refusals = append(refusals, studyRefusal{Strategy: c.Strategy, Frame: c.Timeframe, Reason: c.Reason, Count: c.Count})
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
