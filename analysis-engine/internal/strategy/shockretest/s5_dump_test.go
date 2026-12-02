package shockretest_test

// S5 rollback proof (guarded by S5_DUMP_OUT): runs Detect as of every M5 bar of a real XAU capture and writes every setup and every rejection. Run on the commit before
// S5 and on this tree with the rollback keys (S5_DUMP_ROLLBACK=1: widen_to_minimum_zone false, structure_timeframes [M5]); the two files must be identical.

import (
	"encoding/json"
	"fmt"
	"os"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/shockretest"
)

func TestS5DetectDump(t *testing.T) {
	out, capturePath := os.Getenv("S5_DUMP_OUT"), os.Getenv("S5_DUMP_CAPTURE")
	if out == "" || capturePath == "" {
		t.Skip("S5_DUMP_OUT and S5_DUMP_CAPTURE not set")
	}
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
	params := map[string]any{}
	for _, s := range settings.Strategies {
		if s.ID == shockretest.ID {
			for k, v := range s.Parameters {
				params[k] = v
			}
		}
	}
	if os.Getenv("S5_DUMP_ROLLBACK") != "" {
		params["widen_to_minimum_zone"] = false
		params["structure_timeframes"] = []any{"M5"}
	}
	cfg, err := shockretest.ParseConfig(params)
	if err != nil {
		t.Fatal(err)
	}
	capture, err := replaycapture.Load(capturePath)
	if err != nil {
		t.Fatal(err)
	}
	m5, err := capture.Candles(market.M5)
	if err != nil {
		t.Fatal(err)
	}
	f, err := os.Create(out)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	enc := json.NewEncoder(f)
	frames := map[market.Timeframe][]market.Candle{}
	for _, tf := range []market.Timeframe{market.M15, market.H1} {
		if frames[tf], err = capture.Candles(tf); err != nil {
			t.Fatal(err)
		}
	}
	for i := 150; i < len(m5); i++ {
		a := shockretest.DetectAsOf(cfg, shockretest.Input{M5: m5[:i+1], Frames: frames}, i)
		for _, s := range a.Setups {
			_ = enc.Encode(fmt.Sprintf("S %d %s %d %.5f %.5f %.5f %.5f %s", i, s.Direction, s.ConfirmedAt, s.EntryLow, s.EntryHigh, s.Stop, s.Target, s.Frame))
		}
		for _, r := range a.Rejections {
			_ = enc.Encode(fmt.Sprintf("R %d %s %s %d %s", i, r.Direction, r.Reason, r.At, r.Frame))
		}
	}
}
