package asiarange

import (
	"math"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
)

// PR-MATH1: the sweep floor, the reclaim buffer and the stop buffer are max(k x ATR, multiple x spread), published in pips and in ATR.

func flatBars(n int, rng float64) []market.Candle {
	out := make([]market.Candle, n)
	for i := range out {
		out[i] = market.Candle{Time: barTime + int64(i)*300, Open: 4000, High: 4000 + rng/2, Low: 4000 - rng/2, Close: 4000.3, Volume: 1}
	}
	return out
}

func noiseDetector(cfg Config, bars []market.Candle) *detector {
	return &detector{cfg: cfg, ob: bars, m5: bars, level: 4000, asOf: len(bars) - 1, kind: KindSweepReclaim, dir: market.Buy, sign: 1,
		anchor: Anchor{High: 4040, Low: 3980}, atr5: indicator.NewWilderWindow(bars, 14, 140)}
}

func noiseConfig() Config {
	return Config{PipSize: 0.1, SpreadPips: 1, StopBufferATR: 0.5, StopBufferSpreadMultiple: 1, MinimumTargetR: 1, MeasuredMoveFraction: 0.5, EntryBandPips: 30}
}

func TestStopBufferIsMaxOfAtrTermAndSpreadTerm(t *testing.T) {
	bars := flatBars(200, 3) // ATR 3.0 = 30 pips
	for _, c := range []struct {
		name      string
		k, mult   float64
		wantPips  float64
		wantATRof float64
	}{
		{"atr term binds", 0.5, 1, 15, 0.5},
		{"spread term binds", 0.001, 4, 4, 4.0 / 30},
	} {
		cfg := noiseConfig()
		cfg.StopBufferATR, cfg.StopBufferSpreadMultiple = c.k, c.mult
		d := noiseDetector(cfg, bars)
		var s Setup
		if reason := d.finishGeometry(episode{d: d, confirm: len(bars) - 1}, 3999.85, 4000.15, 3999, &s); reason != "" {
			t.Fatalf("%s: refused %s", c.name, reason)
		}
		if math.Abs(s.StopBufferPips-c.wantPips) > 1e-6 || math.Abs(s.StopBufferATR-c.wantATRof) > 1e-6 {
			t.Fatalf("%s: buffer %v pips %v ATR, want %v pips %v ATR", c.name, s.StopBufferPips, s.StopBufferATR, c.wantPips, c.wantATRof)
		}
		if want := 3999 - c.wantPips*0.1; math.Abs(s.Stop-want) > 1e-6 || !(s.Stop < 3999) {
			t.Fatalf("%s: stop %v, want %v beyond the structure extreme", c.name, s.Stop, want)
		}
	}
}

// The same bars at twice the range have twice the ATR: the buffer in pips doubles, in ATR it stays at k.
func TestStopBufferScalesWithTheAtr(t *testing.T) {
	cfg := noiseConfig()
	cfg.StopBufferSpreadMultiple = 0.001
	var a, b Setup
	d1, d2 := noiseDetector(cfg, flatBars(200, 3)), noiseDetector(cfg, flatBars(200, 6))
	if r := d1.finishGeometry(episode{d: d1, confirm: 199}, 3999.85, 4000.15, 3999, &a); r != "" {
		t.Fatal(r)
	}
	if r := d2.finishGeometry(episode{d: d2, confirm: 199}, 3999.85, 4000.15, 3999, &b); r != "" {
		t.Fatal(r)
	}
	if math.Abs(b.StopBufferPips/a.StopBufferPips-2) > 1e-6 || math.Abs(a.StopBufferATR-b.StopBufferATR) > 1e-9 {
		t.Fatalf("buffer %v -> %v pips, %v -> %v ATR", a.StopBufferPips, b.StopBufferPips, a.StopBufferATR, b.StopBufferATR)
	}
}

// The sweep parameters the shared sweep finder reads are the formula's two terms, not a pip count.
func TestSweepParamsCarryTheFormulaTerms(t *testing.T) {
	cfg := noiseConfig()
	cfg.MinimumSweepATR, cfg.MinimumSweepSpreadMultiple, cfg.MinimumReclaimATR, cfg.MinimumReclaimSpreadMultiple = 0.16, 1, 0.27, 2
	p := noiseDetector(cfg, flatBars(30, 3)).sweepParams()
	if p.MinSweepATR != 0.16 || p.MinSweepSpreadMultiple != 1 || p.MinReclaimATR != 0.27 || p.MinReclaimSpreadMultiple != 2 || math.Abs(p.SpreadPrice-0.1) > 1e-12 {
		t.Fatalf("%+v", p)
	}
}
