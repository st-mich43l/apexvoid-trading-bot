package replaycapture_test

import (
	"math"
	"strings"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/zone"
)

// walkAll walks the harness over every closed M5 of its capture.
func (h *harness) walkAll() walked {
	m5 := h.frames[market.M5]
	return h.walk(m5[0].Time+300, m5[len(m5)-1].Time+300)
}

func stageOf(w walked, stage string) *opportunity.SwingContext {
	for i := range w.stages {
		if w.stages[i].stage.Stage == stage {
			return &w.stages[i].stage
		}
	}
	return nil
}

func lastEnded(w walked) *opportunity.SwingContext {
	var out *opportunity.SwingContext
	for i := range w.stages {
		if w.stages[i].stage.Stage == opportunity.SwingStageEnded {
			out = &w.stages[i].stage
		}
	}
	return out
}

// A bullish month publishes an executable BUY, in the stages the plan promises: armed, then the M30 setup, then (at the M5 confirmation) the executable opportunity.
func TestSwingBuyPublishesExecutable(t *testing.T) {
	h := newHarness(t, buySetup(setupPublished).capture(), nil)
	w := h.walkAll()
	if len(w.candidates) == 0 {
		t.Fatalf("no executable opportunity; stages %d refusals %v", len(w.stages), w.refusals)
	}
	armed, setup := stageOf(w, opportunity.SwingStageArmed), stageOf(w, opportunity.SwingStageM30Setup)
	if armed == nil || setup == nil {
		t.Fatalf("stages armed=%v m30_setup=%v, want both", armed != nil, setup != nil)
	}
	if w.stages[0].stage.Stage != opportunity.SwingStageArmed {
		t.Fatalf("first stage = %s, want armed", w.stages[0].stage.Stage)
	}
	for _, c := range w.candidates {
		if c.Strategy != "htf_swing" || c.Direction != market.Buy || c.ObservedTimeframe != "" && c.ObservedTimeframe != market.M5 {
			t.Fatalf("candidate identity: %+v", c)
		}
		if c.Swing == nil || c.Swing.Stage != opportunity.SwingStageExecutable || c.Swing.M5 == nil {
			t.Fatalf("candidate has no executable swing context: %+v", c.Swing)
		}
		// The entry is the M30 zone, unchanged by the M5 confirmation, and sits at or above the technical stop.
		if c.Entry.Low != setup.M30.ZoneLow || c.Entry.High != setup.M30.ZoneHigh {
			t.Fatalf("entry %.2f-%.2f, want the M30 zone %.2f-%.2f", c.Entry.Low, c.Entry.High, setup.M30.ZoneLow, setup.M30.ZoneHigh)
		}
		// The stop is the HTF invalidation plus a buffer: below the M30 protected low and below the H4 distal edge, never the M5 low.
		stop := float64(c.Invalidation.Price)
		if !(stop < setup.M30.ProtectedLow && stop < setup.H4.Distal) {
			t.Fatalf("stop %.2f is not below the M30 protected low %.2f and the H4 distal %.2f", stop, setup.M30.ProtectedLow, setup.H4.Distal)
		}
		if math.Abs(stop-setup.Stop) > 0.011 || math.Abs(c.Swing.Stop-stop) > 1e-9 {
			t.Fatalf("stop moved between the M30 setup (%.2f) and the executable (%.2f / %.2f): the M5 never sets the stop", setup.Stop, stop, c.Swing.Stop)
		}
		// Targets: TP1 >= min_tp1_r and the last >= min_final_r, R measured from the proximal edge; strictly increasing; labelled.
		if len(c.Targets) < 2 || len(c.Swing.Targets) != len(c.Targets) {
			t.Fatalf("targets %d / swing targets %d", len(c.Targets), len(c.Swing.Targets))
		}
		risk := c.Entry.High - stop
		for i, tg := range c.Swing.Targets {
			r := (tg.Price - c.Entry.High) / risk
			if math.Abs(r-tg.R) > 0.02 || tg.Label == "" {
				t.Fatalf("target %d: R %.2f labelled %q, recomputed %.2f", i, tg.R, tg.Label, r)
			}
			if i > 0 && tg.Price <= c.Swing.Targets[i-1].Price {
				t.Fatalf("targets not increasing: %+v", c.Swing.Targets)
			}
		}
		if c.Swing.Targets[0].R < 1.0-1e-9 || c.Swing.Targets[len(c.Swing.Targets)-1].R < 2.0-1e-9 {
			t.Fatalf("room: TP1 %.2fR, last %.2fR", c.Swing.Targets[0].R, c.Swing.Targets[len(c.Swing.Targets)-1].R)
		}
		if c.Reaction == nil || c.Swing.M5.Confirmation == "" || c.Swing.M5.Confirmation != string(c.Reaction.Pattern) {
			t.Fatalf("reaction %+v vs swing m5 %+v", c.Reaction, c.Swing.M5)
		}
		if c.ExpiresAt != setup.ValidUntil {
			t.Fatalf("expires %d, want the setup's validity %d", c.ExpiresAt, setup.ValidUntil)
		}
	}
	if ended := lastEnded(w); ended == nil || ended.Reason != "setup_expired" {
		t.Fatalf("last ended stage = %+v, want setup_expired", ended)
	}
}

// The same market, run twice, publishes the same opportunities with the same ids, and the strategy publishes nothing when it is not given the frames.
func TestSwingIsDeterministic(t *testing.T) {
	c := buySetup(setupPublished).capture()
	a, b := newHarness(t, c, nil).walkAll(), newHarness(t, c, nil).walkAll()
	if len(a.candidates) == 0 || len(a.candidates) != len(b.candidates) {
		t.Fatalf("candidates %d vs %d", len(a.candidates), len(b.candidates))
	}
	for i := range a.candidates {
		if a.candidates[i].ID != b.candidates[i].ID {
			t.Fatalf("candidate %d id %s vs %s", i, a.candidates[i].ID, b.candidates[i].ID)
		}
	}
}

// A SELL is the exact mirror of a BUY: the same market reflected publishes the mirrored plan.
func TestSwingSellMirrorsBuy(t *testing.T) {
	buy := buySetup(setupPublished).capture()
	sell := s5Reflected(buy, 8000)
	bw, sw := newHarness(t, buy, nil).walkAll(), newHarness(t, sell, nil).walkAll()
	if len(bw.candidates) == 0 || len(bw.candidates) != len(sw.candidates) {
		t.Fatalf("BUY %d vs SELL %d candidates (refusals %v / %v)", len(bw.candidates), len(sw.candidates), bw.refusals, sw.refusals)
	}
	for i := range bw.candidates {
		b, s := bw.candidates[i], sw.candidates[i]
		if s.Direction != market.Sell || s.Swing == nil || s.Swing.Direction != "SELL" {
			t.Fatalf("SELL candidate: %+v", s)
		}
		near := func(a, b float64) bool { return math.Abs(a-b) < 0.02 }
		if !near(8000-b.Entry.Low, s.Entry.High) || !near(8000-b.Entry.High, s.Entry.Low) || !near(8000-float64(b.Invalidation.Price), float64(s.Invalidation.Price)) {
			t.Fatalf("entry/stop not mirrored: BUY %.2f-%.2f stop %.2f, SELL %.2f-%.2f stop %.2f", b.Entry.Low, b.Entry.High, float64(b.Invalidation.Price), s.Entry.Low, s.Entry.High, float64(s.Invalidation.Price))
		}
		if len(b.Swing.Targets) != len(s.Swing.Targets) {
			t.Fatalf("targets %d vs %d", len(b.Swing.Targets), len(s.Swing.Targets))
		}
		for k := range b.Swing.Targets {
			if !near(8000-b.Swing.Targets[k].Price, s.Swing.Targets[k].Price) || math.Abs(b.Swing.Targets[k].R-s.Swing.Targets[k].R) > 0.02 {
				t.Fatalf("target %d: BUY %+v SELL %+v", k, b.Swing.Targets[k], s.Swing.Targets[k])
			}
		}
		if s.Entry.Low >= s.Entry.High || float64(s.Invalidation.Price) <= s.Entry.High {
			t.Fatalf("SELL geometry: entry %.2f-%.2f stop %.2f", s.Entry.Low, s.Entry.High, float64(s.Invalidation.Price))
		}
	}
}

// The refusals the plan names, each reached by one change of one threshold on the market above (and counted once per setup).
func TestSwingRefusals(t *testing.T) {
	c := buySetup(setupPublished).capture()
	cases := []struct {
		name   string
		params map[string]any
		reason string
		noPlan bool
	}{
		{"insufficient_room", map[string]any{"min_final_r": 80.0}, "insufficient_room", true},
		{"stop_beyond_d1_atr", map[string]any{"max_stop_d1_atr": 0.01}, "stop_beyond_d1_atr", true},
		{"zone_below_minimum_width", map[string]any{"entry_zone_minimum_width_pips": 5000.0}, "m30_zone_below_minimum_width", true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			w := newHarness(t, c, tc.params).walkAll()
			if w.refusals[tc.reason] == 0 {
				t.Fatalf("refusals %v, want %s", w.refusals, tc.reason)
			}
			if tc.noPlan && len(w.candidates) != 0 {
				t.Fatalf("published %d candidates despite %s", len(w.candidates), tc.reason)
			}
			if ended := lastEnded(w); ended == nil || ended.Reason != tc.reason {
				t.Fatalf("ended stage %+v, want reason %s", ended, tc.reason)
			}
		})
	}
}

func TestSwingPOIFailedEndsTheSetup(t *testing.T) {
	w := newHarness(t, buySetup(setupFailsPOI).capture(), nil).walkAll()
	if len(w.candidates) != 0 || w.refusals["poi_failed"] == 0 {
		t.Fatalf("candidates %d refusals %v, want none and poi_failed", len(w.candidates), w.refusals)
	}
	if ended := lastEnded(w); ended == nil || ended.Reason != "poi_failed" {
		t.Fatalf("ended stage %+v", ended)
	}
	if stageOf(w, opportunity.SwingStageM30Setup) != nil {
		t.Fatal("an M30 setup was reported for a point of interest that failed")
	}
}

func TestSwingRanAwayEndsTheSetup(t *testing.T) {
	w := newHarness(t, buySetup(setupRunsAway).capture(), nil).walkAll()
	if len(w.candidates) != 0 || w.refusals["ran_away"] == 0 {
		t.Fatalf("candidates %d refusals %v, want none and ran_away", len(w.candidates), w.refusals)
	}
	if ended := lastEnded(w); ended == nil || ended.Reason != "ran_away" {
		t.Fatalf("ended stage %+v", ended)
	}
}

func TestSwingFlatDailyHasNoBias(t *testing.T) {
	w := newHarness(t, buySetup(setupFlat).capture(), nil).walkAll()
	if len(w.candidates) != 0 || len(w.stages) != 0 || w.refusals["d1_no_bias"] == 0 {
		t.Fatalf("candidates %d stages %d refusals %v, want only d1_no_bias", len(w.candidates), len(w.stages), w.refusals)
	}
}

// An M5 window that passes without a confirmation is counted and the setup waits for the next touch: a tight window refuses the first touches and the setup still
// publishes later in its life.
func TestSwingM5WaitsForAConfirmation(t *testing.T) {
	c := buySetup(setupPublished).capture()
	full := newHarness(t, c, nil).walkAll()
	tight := newHarness(t, c, map[string]any{"m5_confirmation_window_bars": 1}).walkAll()
	none := newHarness(t, c, map[string]any{"m5_confirmation_window_bars": 1, "engulfing_minimum_range_atr": 50.0}).walkAll()
	if len(full.candidates) == 0 {
		t.Fatal("the baseline publishes nothing")
	}
	if tight.refusals["m5_no_confirmation"] == 0 && len(tight.candidates) >= len(full.candidates) {
		t.Fatalf("a one-bar window changed nothing: refusals %v candidates %d vs %d", tight.refusals, len(tight.candidates), len(full.candidates))
	}
	if none.refusals["m5_no_confirmation"] == 0 {
		t.Fatalf("no m5_no_confirmation counted: %v", none.refusals)
	}
	if len(tight.candidates) > 0 && tight.candidates[0].CreatedAt < full.candidates[0].CreatedAt {
		t.Fatal("a tighter window published earlier than the baseline")
	}
}

// The engine itself (technique zones included) runs the strategy end to end on the same market: it reports the stages and never fails the replay.
func TestSwingRunsInsideTheEngine(t *testing.T) {
	c := buySetup(setupPublished).capture()
	run := runSwing(t, c, nil)
	if len(run.stages) == 0 {
		t.Fatalf("the engine reported no swing stage; refusals %v", run.refusals)
	}
	// Disabled, it is invisible: no candidate, no stage.
	doc := mustDoc(t)
	off := []string{"key_level", "confluence_zone", "ifvg", "crt", "flip_zone", "trendline", "break_retest", "impulse_pullback", "range_scalp", "impulse_retrace", "round_number", "asia_range", "shock_retest", "supply", "demand", "order_block", "fvg", "htf_swing"}
	res, err := replaycapture.Replay(doc, c, market.M5, replaycapture.Options{DisabledStrategies: off})
	if err != nil {
		t.Fatal(err)
	}
	if len(res.Discovered) != 0 {
		t.Fatalf("htf_swing disabled still discovered %d", len(res.Discovered))
	}
}

// Real XAU bars of 2 to 3 December 2026 (a bearish D1 month with lower highs and lower lows): the plan reads them without a defect, publishes nothing the real market
// did not give, and says why. The counts are a characterization of the v1 rules on this window, not a claim about the market: the H4 supply the last intermediate break
// left had been closed through (h4_poi_invalidated) or traded into and left (h4_poi_mitigated) before the window, and the bullish side has no D1 bias.
func TestSwingRealXAUWindowIsRefusedForTheRightReasons(t *testing.T) {
	c, err := replaycapture.Load("testdata/htf_swing_xau_2026-12-03.json")
	if err != nil {
		t.Fatal(err)
	}
	w := newHarness(t, c, nil).walkAll()
	if len(w.candidates) != 0 || len(w.stages) != 0 {
		t.Fatalf("published %d opportunities and %d stages on a window with no live point of interest", len(w.candidates), len(w.stages))
	}
	for reason, want := range map[string]int64{"d1_no_bias": 5, "h4_poi_invalidated": 3, "h4_poi_mitigated": 3} {
		if w.refusals[reason] != want {
			t.Fatalf("refusals %v, want %s = %d", w.refusals, reason, want)
		}
	}
}

// Technical targets read the opposing H4 structure the market context carries: a supply zone between the entry and the first target refuses the setup, and a supply
// zone far enough away becomes the first target itself, labelled with its source.
func TestSwingTargetsAndHurdle(t *testing.T) {
	c := buySetup(setupPublished).capture()
	base := newHarness(t, c, nil).walkAll()
	setup := stageOf(base, opportunity.SwingStageM30Setup)
	if setup == nil {
		t.Fatal("the baseline has no M30 setup")
	}
	risk := setup.M30.ZoneHigh - setup.Stop
	supplyAt := func(prox, width float64) []zone.Zone {
		return []zone.Zone{{ID: "h4-supply", Kind: zone.KindSupply, Side: zone.Supply, Low: market.Price(prox), High: market.Price(prox + width), Timeframe: market.H4}}
	}
	// A supply 0.4R above the proximal edge sits before any 1R target: the setup is refused.
	h := newHarness(t, c, nil)
	h.zones[market.H4] = supplyAt(setup.M30.ZoneHigh+0.4*risk, 3)
	w := h.walkAll()
	if len(w.candidates) != 0 || w.refusals["h4_supply_before_tp1"] == 0 {
		t.Fatalf("hurdle: candidates %d refusals %v", len(w.candidates), w.refusals)
	}
	// A supply 1.5R above is the first target (short of its proximal edge by the front-run), so nothing stands between the entry and it.
	h = newHarness(t, c, nil)
	prox := setup.M30.ZoneHigh + 1.5*risk
	h.zones[market.H4] = supplyAt(prox, 3)
	w = h.walkAll()
	if len(w.candidates) == 0 {
		t.Fatalf("a supply 1.5R away refused the setup: %v", w.refusals)
	}
	tp1 := w.candidates[0].Swing.Targets[0]
	if tp1.Source != "supply_zone" || !(tp1.Price < prox) || tp1.Price < prox-0.1*setup.ATR.M30-1e-6 {
		t.Fatalf("TP1 = %+v, want the supply zone's proximal %.2f less the front-run", tp1, prox)
	}
	if math.Abs(tp1.R-1.5) > 0.1 {
		t.Fatalf("TP1 R = %.2f, want about 1.5", tp1.R)
	}
}

// The same refusals on the mirrored market: a SELL ends for the same reason a BUY does.
func TestSwingSellRefusalsMirrorBuy(t *testing.T) {
	published := s5Reflected(buySetup(setupPublished).capture(), 8000)
	for name, tc := range map[string]struct {
		capture *replaycapture.Capture
		params  map[string]any
		reason  string
	}{
		"insufficient_room":  {published, map[string]any{"min_final_r": 80.0}, "insufficient_room"},
		"stop_beyond_d1_atr": {published, map[string]any{"max_stop_d1_atr": 0.01}, "stop_beyond_d1_atr"},
		"poi_failed":         {s5Reflected(buySetup(setupFailsPOI).capture(), 8000), nil, "poi_failed"},
		"ran_away":           {s5Reflected(buySetup(setupRunsAway).capture(), 8000), nil, "ran_away"},
	} {
		t.Run(name, func(t *testing.T) {
			w := newHarness(t, tc.capture, tc.params).walkAll()
			if len(w.candidates) != 0 || w.refusals[tc.reason] == 0 {
				t.Fatalf("candidates %d refusals %v, want none and %s", len(w.candidates), w.refusals, tc.reason)
			}
			if ended := lastEnded(w); ended == nil || ended.Reason != tc.reason || ended.Direction != "SELL" {
				t.Fatalf("ended stage %+v, want a SELL ended by %s", ended, tc.reason)
			}
		})
	}
}

// Targets closer together than merge_r are one target: the lower level is kept and the others say which one absorbed them.
func TestSwingMergesNearbyTargets(t *testing.T) {
	c := buySetup(setupPublished).capture()
	w := newHarness(t, c, map[string]any{"merge_r": 50.0, "min_final_r": 1.0}).walkAll()
	setup := stageOf(w, opportunity.SwingStageM30Setup)
	if setup == nil {
		t.Fatalf("no M30 setup: %v", w.refusals)
	}
	kept, merged := 0, 0
	for _, candidate := range setup.Candidates {
		switch {
		case strings.HasPrefix(candidate.Reason, "merged_into:"):
			merged++
		case candidate.Kept && candidate.Reason != "d1_draw":
			kept++
		}
	}
	if kept != 1 || merged == 0 {
		t.Fatalf("kept %d merged %d of %+v, want one kept level and the rest merged into it", kept, merged, setup.Candidates)
	}
}

// The funnel facts a stage does not record: each touch, each confirmation and each refusal once, under its own identity.
func TestSwingReportsFunnelEvents(t *testing.T) {
	w := newHarness(t, buySetup(setupPublished).capture(), nil).walkAll()
	count := map[string]int{}
	for key, e := range w.events {
		if key != e.Key || e.At == 0 {
			t.Fatalf("event %q: %+v", key, e)
		}
		if (e.Kind == opportunity.SwingEventRefused) != (e.Reason != "") {
			t.Fatalf("only a refusal carries a reason: %+v", e)
		}
		count[e.Kind]++
	}
	confirmed := map[int64]bool{}
	for _, candidate := range w.candidates {
		confirmed[candidate.Swing.M5.ConfirmationTime] = true
	}
	if count[opportunity.SwingEventM5Confirmed] < len(confirmed) || count[opportunity.SwingEventM5Touch] < count[opportunity.SwingEventM5Confirmed] {
		t.Fatalf("events %v for %d published confirmations", count, len(confirmed))
	}
}
