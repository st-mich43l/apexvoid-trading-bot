package replaycapture_test

import (
	"fmt"
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/htfswing"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/zone"
	"math"
	"sort"
	"testing"
	"time"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

// A synthetic XAU market for the HTF swing tests: one deterministic M5 path (piecewise-linear waypoints in hours, plus a seeded wiggle) from which every frame (M30, H4, D1)
// is aggregated, so the frames always agree. Prices are the real XAU scale (pip 0.1).
type waypoint struct{ hour, price float64 }

const synthStart int64 = 1790812800 // 2026-10-01 00:00 UTC (a multiple of one day)

type synth struct {
	waypoints       []waypoint
	m30From, m5From float64 // hours from the start at which the M30 and M5 events begin (earlier bars are history only for H4 and D1)
	wiggle          float64
	seed            uint64
}

func (s *synth) rand() float64 {
	s.seed = s.seed*6364136223846793005 + 1442695040888963407
	return float64(s.seed>>33) / float64(1<<31)
}

func (s *synth) line(h float64) float64 {
	w := s.waypoints
	if h <= w[0].hour {
		return w[0].price
	}
	for i := 1; i < len(w); i++ {
		if h <= w[i].hour {
			f := (h - w[i-1].hour) / (w[i].hour - w[i-1].hour)
			return w[i-1].price + f*(w[i].price-w[i-1].price)
		}
	}
	return w[len(w)-1].price
}

func (s *synth) m5() [][]float64 {
	if s.seed == 0 {
		s.seed = 7
	}
	n := int(s.waypoints[len(s.waypoints)-1].hour * 12)
	rows := make([][]float64, 0, n)
	prev := s.line(0)
	for i := 0; i < n; i++ {
		c := s.line(float64(i+1)/12) + (s.rand()-0.5)*s.wiggle
		o := prev
		hi := math.Max(o, c) + s.rand()*s.wiggle*0.6
		lo := math.Min(o, c) - s.rand()*s.wiggle*0.6
		rows = append(rows, []float64{float64(synthStart + int64(i)*300), round2(o), round2(hi), round2(lo), round2(c), 100})
		prev = c
	}
	return rows
}

func round2(v float64) float64 { return math.Round(v*100) / 100 }

func aggregateRows(rows [][]float64, seconds int64) [][]float64 {
	var out [][]float64
	for _, r := range rows {
		t := int64(r[0])
		start := t - t%seconds
		if len(out) == 0 || int64(out[len(out)-1][0]) != start {
			out = append(out, []float64{float64(start), r[1], r[2], r[3], r[4], r[5]})
			continue
		}
		last := out[len(out)-1]
		last[2], last[3], last[4], last[5] = math.Max(last[2], r[2]), math.Min(last[3], r[3]), r[4], last[5]+r[5]
	}
	return out
}

// capture is the whole synthetic market as a replay capture; a frame's rows before its From hour are dropped (M30 and M5) so the engine sees them only as a window.
func (s *synth) capture() *replaycapture.Capture {
	m5 := s.m5()
	after := func(rows [][]float64, from float64) [][]float64 {
		cut := float64(synthStart) + from*3600
		i := sort.Search(len(rows), func(i int) bool { return rows[i][0] >= cut })
		return rows[i:]
	}
	return &replaycapture.Capture{Version: 1, Symbol: "XAU", Columns: []string{"t", "open", "high", "low", "close", "volume"}, Timeframes: map[string][][]float64{
		"M5": after(m5, s.m5From), "M30": after(aggregateRows(m5, 1800), s.m30From), "H4": aggregateRows(m5, 14400), "D1": aggregateRows(m5, 86400),
	}}
}

type swingRun struct {
	candidates []opportunity.Candidate
	stages     []stageSeen
	refusals   map[string]int64
	ctx        *analysiscontext.MarketContext
}

type stageSeen struct {
	at    int64
	frame market.Timeframe
	stage opportunity.SwingContext
}

func runSwing(t *testing.T, c *replaycapture.Capture, params map[string]any) swingRun {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	var off []string
	for _, other := range []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest", "supply", "demand", "order_block", "fvg"} {
		off = append(off, other)
	}
	rec := telemetry.NewRecorder()
	var run swingRun
	seen := map[string]bool{}
	opts := replaycapture.Options{DisabledStrategies: off, Telemetry: rec, OnEvaluation: func(e engine.Evaluation) {
		run.ctx = e.Context
		for _, st := range e.SwingStages {
			key := fmt.Sprintf("%s|%s|%s|%s", st.POIID, st.Stage, st.SetupID, st.Reason)
			if !seen[key] {
				seen[key] = true
				run.stages = append(run.stages, stageSeen{at: e.BarTime, frame: e.Timeframe, stage: st})
			}
		}
	}}
	opts.StrategyParameters = map[string]map[string]any{"htf_swing": mechanismParams(t, c, "htf_swing", params)}
	res, err := replaycapture.Replay(doc, c, market.M5, opts)
	if err != nil {
		t.Fatal(err)
	}
	for _, cand := range res.Discovered {
		if cand.Strategy == "htf_swing" {
			run.candidates = append(run.candidates, cand)
		}
	}
	run.refusals = map[string]int64{}
	_, counts := rec.Snapshot()
	for _, cs := range counts {
		if cs.Strategy == "htf_swing" {
			run.refusals[cs.Reason] += cs.Count
		}
	}
	return run
}

func (r swingRun) dump(t *testing.T) {
	t.Helper()
	for _, s := range r.stages {
		t.Logf("%s %s %s %s stop=%.2f", time.Unix(s.at, 0).UTC().Format("01-02 15:04"), s.frame, s.stage.Stage, s.stage.Reason, s.stage.Stop)
	}
	for _, s := range r.stages {
		if s.stage.Stage == opportunity.SwingStageM30Setup {
			st := s.stage
			t.Logf("m30_setup zone %.2f-%.2f stop %.2f (%.0f pips) inv %.2f valid_until %s", st.M30.ZoneLow, st.M30.ZoneHigh, st.Stop, st.StopPips, st.Invalidation, time.Unix(st.ValidUntil, 0).UTC().Format("01-02 15:04"))
			for _, tg := range st.Targets {
				t.Logf("   target %.2f %.1fR %s", tg.Price, tg.R, tg.Label)
			}
		}
	}
	for _, c := range r.candidates {
		t.Logf("candidate %s %s entry %.2f-%.2f inv %.2f targets %d", c.ID, c.Direction, c.Entry.Low, c.Entry.High, float64(c.Invalidation.Price), len(c.Targets))
	}
	t.Logf("refusals %v", r.refusals)
}

// setupKind selects how the engineered tail of the bullish month ends.
type setupKind int

const (
	setupPublished setupKind = iota // the M30 CHoCH, a retrace into the M30 zone, then the run
	setupFailsPOI                   // the post-touch low closes below the point of interest's distal edge (poi_failed)
	setupRunsAway                   // the rally after the CHoCH never returns to the zone (ran_away)
	setupFlat                       // no D1 trend at all (d1_no_bias)
)

// buySetup is a bullish XAU month: a zigzag D1 uptrend, a base that an impulse leaves through the prior high, a slow retrace into that base (the H4 point of
// interest), an M30 change of character after the touch and a retrace into the M30 zone for the M5 execution.
func buySetup(kind setupKind) *synth {
	w := []waypoint{{0, 3000}}
	price, hour := 3000.0, 0.0
	if kind == setupFlat {
		for i := 0; i < 24; i++ {
			price = 3000 + float64(i%2)*20
			hour += 30
			w = append(w, waypoint{hour, price})
		}
		return &synth{waypoints: w, m30From: hour - 150, m5From: hour - 60, wiggle: 2.0, seed: 11}
	}
	for i := 0; i < 6; i++ {
		price += 220
		hour += 120
		w = append(w, waypoint{hour, price})
		price -= 100
		hour += 72
		w = append(w, waypoint{hour, price})
	}
	// price is now the last higher low; the engineered tail follows it.
	tail := []waypoint{
		{hour + 24, price + 70},  // swing high H1
		{hour + 40, price + 20},  // pullback into the base
		{hour + 64, price + 20},  // base (a quiet range)
		{hour + 84, price + 110}, // impulse through H1
		{hour + 96, price + 125}, // the leg's high
		{hour + 190, price + 34}, // the top of the base zone: the touch
		{hour + 196, price + 24},
		{hour + 200, price + 28}, // bounce (the M30 lower high)
	}
	switch kind {
	case setupFailsPOI:
		tail = append(tail, []waypoint{{hour + 205, price + 2}, {hour + 215, price + 4}, {hour + 240, price + 60}}...)
	case setupRunsAway:
		tail = append(tail, []waypoint{{hour + 205, price + 19}, {hour + 209, price + 30}, {hour + 212, price + 70}, {hour + 219, price + 140}, {hour + 232, price + 150}}...)
	default:
		tail = append(tail, []waypoint{{hour + 205, price + 19}, {hour + 209, price + 30}, {hour + 214, price + 25}, {hour + 216, price + 26}, {hour + 224, price + 70}, {hour + 240, price + 118}}...)
	}
	w = append(w, tail...)
	return &synth{waypoints: w, m30From: w[len(w)-1].hour - 150, m5From: w[len(w)-1].hour - 60, wiggle: 2.0, seed: 11}
}

// ---- the unit-level harness: a hand-built MarketContext per closed M5, real structure, explicit zones ----

type harness struct {
	t        *testing.T
	settings engine.Settings
	frames   map[market.Timeframe][]market.Candle
	zones    map[market.Timeframe][]zone.Zone // explicit zones (none by default: the swing plan reads opposing H4 zones, and a hand-built context has no technique detectors)
	depth    map[market.Timeframe]int
	strategy strategy.Strategy
}

func newHarness(t *testing.T, c *replaycapture.Capture, params map[string]any) *harness {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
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
	h := &harness{t: t, settings: settings, frames: map[market.Timeframe][]market.Candle{}, zones: map[market.Timeframe][]zone.Zone{},
		depth: map[market.Timeframe]int{market.M5: 1000, market.M30: 300, market.H4: 300, market.D1: 200}}
	for name := range c.Timeframes {
		candles, err := c.Candles(market.Timeframe(name))
		if err != nil {
			t.Fatal(err)
		}
		h.frames[market.Timeframe(name)] = candles
	}
	for _, cfg := range settings.Strategies {
		if cfg.ID != "htf_swing" {
			continue
		}
		merged := map[string]any{}
		for k, v := range cfg.Parameters {
			merged[k] = v
		}
		for k, v := range params {
			merged[k] = v
		}
		cfg.Parameters = merged
		st, err := htfswing.New(cfg)
		if err != nil {
			t.Fatal(err)
		}
		h.strategy = st
	}
	if h.strategy == nil {
		t.Fatal("htf_swing is not configured")
	}
	return h
}

// context is the market as of the close time `now` (every frame cut to its closed bars, then to the engine's history depth).
func (h *harness) context(now int64) *analysiscontext.MarketContext {
	ctx := &analysiscontext.MarketContext{Symbol: "XAU", Timeframes: map[market.Timeframe]*analysiscontext.TimeframeContext{}}
	for tf, candles := range h.frames {
		minutes, _ := tf.Minutes()
		n := sort.Search(len(candles), func(i int) bool { return candles[i].Time+int64(minutes)*60 > now })
		window := candles[:n]
		if d := h.depth[tf]; len(window) > d {
			window = window[len(window)-d:]
		}
		if len(window) == 0 {
			continue
		}
		atr, err := indicator.CanonicalATR(window, 14, indicator.AlgorithmWilder)
		if err != nil {
			continue
		}
		tc := &analysiscontext.TimeframeContext{Timeframe: tf, Candles: window, Structure: structure.Update(window, atr, tf, h.settings.Structure)}
		tc.Zones.Zones = h.zones[tf]
		ctx.Timeframes[tf] = tc
	}
	return ctx
}

type walked struct {
	candidates []opportunity.Candidate
	stages     []stageSeen
	refusals   map[string]int64
	// events are the funnel facts the strategy reported, by identity.
	events map[string]opportunity.SwingEvent
}

// walk evaluates the strategy at every closed M5 from `from` to `to` (unix seconds, close times) and returns what it published.
func (h *harness) walk(from, to int64) walked {
	w := walked{refusals: map[string]int64{}, events: map[string]opportunity.SwingEvent{}}
	seen := map[string]bool{}
	for _, bar := range h.frames[market.M5] {
		now := bar.Time + 300
		if now < from || now > to {
			continue
		}
		ctx := h.context(now)
		if ctx.Timeframes[market.M5] == nil {
			continue
		}
		for _, c := range h.strategy.(strategy.ClosedFrameEvaluator).EvaluateClosed(ctx, market.M5) {
			w.candidates = append(w.candidates, c)
		}
		if reporter, ok := h.strategy.(strategy.SwingStageReporter); ok {
			if stages, events, known := reporter.TakeSwingStages(); known {
				for _, e := range events {
					if _, seen := w.events[e.Key]; !seen {
						w.events[e.Key] = e
					}
				}
				for _, st := range stages {
					key := fmt.Sprintf("%s|%s|%s|%s", st.POIID, st.Stage, st.SetupID, st.Reason)
					if !seen[key] {
						seen[key] = true
						w.stages = append(w.stages, stageSeen{at: now, frame: market.M5, stage: st})
					}
				}
			}
		}
		if reporter, ok := h.strategy.(strategy.RefusalReporter); ok {
			for r, n := range reporter.TakeRefusals() {
				w.refusals[r.Reason] += n
			}
		}
	}
	return w
}

func (w walked) dump(t *testing.T) {
	t.Helper()
	for _, s := range w.stages {
		st := s.stage
		t.Logf("%s %s %s stop=%.2f pips=%.0f", time.Unix(s.at, 0).UTC().Format("01-02 15:04"), st.Stage, st.Reason, st.Stop, st.StopPips)
	}
	for _, c := range w.candidates {
		t.Logf("candidate %s %s entry %.2f-%.2f stop %.2f targets %d formed %s created %s expires %s", c.ID[:12], c.Direction, c.Entry.Low, c.Entry.High, float64(c.Invalidation.Price), len(c.Targets), time.Unix(c.FormedAt, 0).UTC().Format("01-02 15:04"), time.Unix(c.CreatedAt, 0).UTC().Format("01-02 15:04"), time.Unix(c.ExpiresAt, 0).UTC().Format("01-02 15:04"))
		if c.Reaction != nil {
			t.Logf("   reaction %s at %s", c.Reaction.Pattern, time.Unix(c.Reaction.ConfirmationBarTime, 0).UTC().Format("01-02 15:04"))
		}
		for _, tg := range c.Targets {
			t.Logf("   target %.2f", float64(tg.Price.Price))
		}
		if c.Swing != nil && c.Swing.M5 != nil {
			t.Logf("   swing m5 %+v setup %s", *c.Swing.M5, c.Swing.SetupID)
		}
	}
	t.Logf("refusals %v", w.refusals)
}

func mustDoc(t *testing.T) *config.Document {
	t.Helper()
	doc, err := config.ResolveDocument("../../../config/apexvoid.yml")
	if err != nil {
		t.Fatal(err)
	}
	return doc
}
