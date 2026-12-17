package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-PAR1b: -capture with -setup-png-dir renders the setup-focused image of a chosen opportunity, found by ID prefix, exactly as -bars mode does.
func TestCaptureSetupPNG(t *testing.T) {
	const capture = "../../internal/replaycapture/testdata/shock_retest_xau_2026-12-01.json"
	const config = "../../../config/apexvoid.yml"
	envelopes := filepath.Join(t.TempDir(), "env.jsonl")
	if err := runCapture(capture, config, market.Symbol("XAU"), market.Timeframe("M5"), envelopes, "", false, capturePNGs{}, nil); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(envelopes)
	if err != nil {
		t.Fatal(err)
	}
	line := strings.SplitN(string(raw), "\n", 2)[0]
	if line == "" {
		t.Skip("the fixture's replay discovers no opportunity under the shipped configuration")
	}
	const marker = `"id":"`
	id := line[strings.Index(line, marker)+len(marker):]
	id = id[:strings.Index(id, `"`)]
	dir := filepath.Join(t.TempDir(), "png")
	pngs := capturePNGs{dir: dir, ids: id[:12] + ",", before: 40, after: 10}
	if err := runCapture(capture, config, market.Symbol("XAU"), market.Timeframe("M5"), "", "", false, pngs, nil); err != nil {
		t.Fatal(err)
	}
	files, err := os.ReadDir(dir)
	if err != nil || len(files) != 1 || !strings.HasSuffix(files[0].Name(), ".png") {
		t.Fatalf("want one PNG, got %v (%v)", files, err)
	}
	if err := runCapture(capture, config, market.Symbol("XAU"), market.Timeframe("M5"), "", "", false, capturePNGs{dir: dir, ids: "no-such-id"}, nil); err == nil {
		t.Fatal("an unknown opportunity id must fail, not write nothing silently")
	}
}
