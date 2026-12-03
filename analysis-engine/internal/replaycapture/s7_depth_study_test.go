package replaycapture_test

// S7 history-depth study (Key Level v14 major book, XAU). Skipped unless S7_STUDY_OUT is set:
//
//	S7_STUDY_CAPTURES=/dir S7_STUDY_OUT=/dir/out S7_DEPTH_H1=2000 S7_DEPTH_M15=2000 [S7_WINDOW_H1=n S7_WINDOW_M15=n] S7_LABEL=name \
//	  go test ./internal/replaycapture -run TestS7DepthStudy -v
//
// It replays one symbol with Key Level only, on a copy of the configuration whose analysis.history.depth (and, optionally, analysis.legacy_read.window_bars) H1 and M15
// are replaced, and writes <out>/<label>_<symbol>.json: every discovered candidate, the strategy_feature counts (kl_major_levels_in_book by source and frame), the wall
// time per M5 event and the heap in use after the run.

import (
	"encoding/json"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

func s7Config(t *testing.T) string {
	t.Helper()
	src, dst := "../../../config", t.TempDir()
	override := func(data, block, key, env string) string {
		v := os.Getenv(env)
		if v == "" {
			return data
		}
		re := regexp.MustCompile(`(?s)(` + regexp.QuoteMeta(block) + `.*?\n\s+` + key + `: )\d+`)
		if !re.MatchString(data) {
			t.Fatalf("%s %s not found", block, key)
		}
		return re.ReplaceAllString(data, "${1}"+v)
	}
	err := filepath.WalkDir(src, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(src, path)
		target := filepath.Join(dst, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if rel == "analysis.yml" {
			s := string(data)
			s = override(s, "    depth:\n", "M15", "S7_DEPTH_M15")
			s = override(s, "    depth:\n", "H1", "S7_DEPTH_H1")
			s = override(s, "    window_bars:\n", "M15", "S7_WINDOW_M15")
			s = override(s, "    window_bars:\n", "H1", "S7_WINDOW_H1")
			data = []byte(s)
		}
		return os.WriteFile(target, data, 0o644)
	})
	if err != nil {
		t.Fatal(err)
	}
	return filepath.Join(dst, "apexvoid.yml")
}

func TestS7DepthStudy(t *testing.T) {
	out := os.Getenv("S7_STUDY_OUT")
	if out == "" {
		t.Skip("S7_STUDY_OUT not set")
	}
	dir, label := os.Getenv("S7_STUDY_CAPTURES"), os.Getenv("S7_LABEL")
	if dir == "" || label == "" {
		t.Fatal("S7_STUDY_CAPTURES and S7_LABEL are required")
	}
	if err := os.MkdirAll(out, 0o755); err != nil {
		t.Fatal(err)
	}
	doc, err := config.ResolveDocument(s7Config(t))
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, id := range strategy.KnownIDs() {
		if id != "key_level" {
			off = append(off, string(id))
		}
	}
	matches, _ := filepath.Glob(filepath.Join(dir, "capture_*.json"))
	for _, path := range matches {
		capture, err := replaycapture.Load(path)
		if err != nil {
			t.Fatal(err)
		}
		if os.Getenv("S7_SYMBOLS") != "" && !strings.Contains(os.Getenv("S7_SYMBOLS"), string(capture.Symbol)) {
			continue
		}
		rec := telemetry.NewRecorder()
		start := time.Now()
		result, err := replaycapture.Replay(doc, capture, market.M5, replaycapture.Options{DisabledStrategies: off, Telemetry: rec})
		if err != nil {
			t.Fatalf("%s: %v", capture.Symbol, err)
		}
		elapsed := time.Since(start)
		runtime.GC()
		var mem runtime.MemStats
		runtime.ReadMemStats(&mem)
		type cand struct {
			ID, Direction string
			CreatedAt     int64
			EntryLow      float64
			EntryHigh     float64
			Stop          float64
			Evidence      []string
		}
		var cands []cand
		for _, c := range result.Discovered {
			x := cand{ID: c.ID, Direction: string(c.Direction), CreatedAt: c.CreatedAt, EntryLow: c.Entry.Low, EntryHigh: c.Entry.High, Stop: float64(c.Invalidation.Price)}
			for _, e := range c.Evidence {
				x.Evidence = append(x.Evidence, e.Code)
			}
			cands = append(cands, x)
		}
		features := map[string]int64{}
		_, counts := rec.Snapshot()
		for _, c := range counts {
			if c.Counter == string(telemetry.CounterStrategyFeature) && c.Strategy == "key_level" {
				features[c.Reason+"/"+c.Value+"/"+c.Timeframe] += c.Count
			}
		}
		events := len(capture.Timeframes["M5"])
		raw, _ := json.Marshal(map[string]any{"symbol": string(capture.Symbol), "label": label, "candidates": cands, "features": features,
			"seconds": elapsed.Seconds(), "ms_per_m5_event": float64(elapsed.Milliseconds()) / float64(events), "heap_mb": float64(mem.HeapAlloc) / 1e6})
		if err := os.WriteFile(filepath.Join(out, label+"_"+string(capture.Symbol)+".json"), raw, 0o644); err != nil {
			t.Fatal(err)
		}
		t.Logf("%s %s: %d candidates, %.1fs, heap %.0f MB", capture.Symbol, label, len(cands), elapsed.Seconds(), float64(mem.HeapAlloc)/1e6)
	}
}
