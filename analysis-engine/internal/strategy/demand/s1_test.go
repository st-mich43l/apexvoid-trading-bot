package demand

import (
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// S1: demand publishes (the mirror of supply's S1 tests: BUY, a band above price touched from above) only on a confirmed reaction, and gains M5 as a structure frame.

// m5Frame is a fixture frame re-timed to five-minute bars, a prefix of it when n > 0 (the ATR series is cut with it).
func m5Frame(frame *analysiscontext.LegacyFrame, n int) *analysiscontext.LegacyFrame {
	bars := append([]market.Candle(nil), frame.Bars...)
	for i := range bars {
		bars[i].Time = int64(1_800_000_000 + i*300)
	}
	atr := append([]float64(nil), frame.ATR...)
	if n > 0 && n < len(bars) {
		bars, atr = bars[:n], atr[:n]
	}
	return &analysiscontext.LegacyFrame{Bars: bars, ATR: atr}
}

func readOn(s *Strategy, frame *analysiscontext.LegacyFrame, tf market.Timeframe) []instance {
	verdict := s.zones.Begin()
	instances, _ := s.structureInstances(frame, tf, frame.Bars, nil, verdict)
	verdict.Publish()
	return instances
}

// quietBand is a flat 4299-4301 band, price above it and `after` bars on the execution frame, price at 4300.
func executionView(s *Strategy, after ...market.Candle) *view {
	var bars []market.Candle
	for i := 0; i < 10; i++ {
		bars = append(bars, market.Candle{Time: int64(1_800_000_000 + i*300), Open: 4305, High: 4305.5, Low: 4304.5, Close: 4305})
	}
	bars = append(bars, after...)
	atr := make([]float64, len(bars))
	for i := range atr {
		atr[i] = 1.5
	}
	s.cfg.ReactionLookbackBars, s.cfg.EngulfingMinimumRangeATR = 3, 0.5
	return &view{frame: &analysiscontext.LegacyFrame{Bars: bars, ATR: atr}, cfg: &s.cfg, price: bars[len(bars)-1].Close, atr: 1.5}
}

func barAt(i int, open, high, low, close float64) market.Candle {
	return market.Candle{Time: int64(1_800_000_000 + (10+i)*300), Open: open, High: high, Low: low, Close: close}
}

// A BUY band 4299-4301 touched by a bar that closes inside it with no rejecting shape is a bare touch.
func TestABareTouchPublishesOnlyWhenConfirmationIsOptional(t *testing.T) {
	bare := barAt(0, 4300.3, 4300.4, 4299.8, 4300.0)
	for _, required := range []bool{true, false} {
		s := testStrategy()
		s.cfg.CandleConfirmationOptional = !required
		conf := executionView(s, bare).reactionFrom(4299, 4301, nil, 0)
		switch {
		case required && conf != nil:
			t.Fatalf("require_confirmation: true must never publish a bare touch, got %+v", conf)
		case !required && (conf == nil || conf.Type != ""):
			t.Fatalf("require_confirmation: false keeps the bare touch (Type empty): %+v", conf)
		}
	}
}

// A real rejection (a wick through the band that closes back above it, bullish) publishes whatever the switch says.
func TestAConfirmedReactionPublishesWhateverTheSwitchSays(t *testing.T) {
	rejection := barAt(0, 4299.6, 4300.2, 4298.5, 4300.1)
	for _, required := range []bool{true, false} {
		s := testStrategy()
		s.cfg.CandleConfirmationOptional = !required
		conf := executionView(s, rejection).reactionFrom(4299, 4301, nil, 0)
		if conf == nil || conf.Type == "" {
			t.Fatalf("require_confirmation=%v: a rejecting bar must confirm with a named pattern, got %+v", required, conf)
		}
	}
}

// An M5 zone is judged on M5's own bars: it is found, carries its frame in its identity, and becomes touchable only on the bar after its departure closes.
func TestAnM5ZoneIsFoundOnItsOwnFrame(t *testing.T) {
	fixture, swing := majorDemandFrame()
	frame := m5Frame(fixture, 0)
	s := swingStrategy(structure.StrengthModerate)
	found := readOn(s, frame, market.M5)
	if len(found) != 1 || found[0].Timeframe != market.M5 || found[0].Formation == nil || found[0].Formation.Swing.BarIndex != swing {
		t.Fatalf("one M5 zone anchored on the swing: %+v", found)
	}
	in := found[0]
	if id := zoneID(in.Timeframe, frame.Bars[in.FrameOrigin].Time); id == zoneID(market.M15, frame.Bars[in.FrameOrigin].Time) {
		t.Fatalf("the frame is part of the zone's identity: %s", id)
	}
	bound := bind(market.M5, frame.Bars, frame.Bars, found, false)
	if len(bound) != 1 || bound[0].TouchableFrom != in.FrameConfirmed+1 {
		t.Fatalf("touchable from the bar after the departure's close (%d), got %+v", in.FrameConfirmed+1, bound)
	}
}

// No look-ahead: a zone is found with exactly the bars that existed when its departure closed, identical to the one the whole history shows, and not one bar earlier.
func TestAnM5ZoneNeverDependsOnLaterBars(t *testing.T) {
	fixture, _ := majorDemandFrame()
	full := m5Frame(fixture, 0)
	s := swingStrategy(structure.StrengthModerate)
	want := readOn(s, full, market.M5)
	if len(want) != 1 {
		t.Fatalf("setup: %d zones", len(want))
	}
	known := want[0].FrameConfirmed + 1 // the bar count at which the departure's last bar has closed
	atKnown := readOn(s, m5Frame(fixture, known), market.M5)
	if len(atKnown) != 1 || atKnown[0].Low != want[0].Low || atKnown[0].High != want[0].High || atKnown[0].FrameOrigin != want[0].FrameOrigin {
		t.Fatalf("the zone at the moment it became known differs from the one the full history shows: %+v vs %+v", atKnown, want)
	}
	if early := readOn(s, m5Frame(fixture, known-1), market.M5); len(early) != 0 {
		t.Fatalf("the zone is not knowable one bar before its departure closed: %+v", early)
	}
}

func decisionAt(tf market.Timeframe, low, high float64) *decision {
	return &decision{inst: instance{Timeframe: tf, Low: low, High: high}}
}

// One candidate per thesis: a zone nested inside this strategy's own qualifying zone on a longer frame is the same thesis and is dropped; the order of the inputs is irrelevant.
func TestANestedLowerFrameZoneIsTheSameThesis(t *testing.T) {
	h1, m15, m5 := decisionAt(market.H1, 4300, 4310), decisionAt(market.M15, 4302, 4306), decisionAt(market.M5, 4303, 4305)
	for _, found := range [][]*decision{{h1, m15, m5}, {m5, m15, h1}} {
		nested := nestedDecisions(found, 0.1)
		for i, d := range found {
			want := d.inst.Timeframe == market.M5
			if nested[i] != want {
				t.Fatalf("%s nested=%v, want %v", d.inst.Timeframe, nested[i], want)
			}
		}
	}
	apart := nestedDecisions([]*decision{decisionAt(market.H1, 4300, 4310), decisionAt(market.M5, 4320, 4323)}, 0.1)
	partial := nestedDecisions([]*decision{decisionAt(market.H1, 4300, 4310), decisionAt(market.M5, 4308, 4313)}, 0.1)
	sameFrame := nestedDecisions([]*decision{decisionAt(market.M15, 4300, 4310), decisionAt(market.M15, 4302, 4306)}, 0.1)
	for name, got := range map[string][]bool{"a different thesis": apart, "a zone only partly inside": partial, "two zones of one frame": sameFrame} {
		if got[0] || got[1] {
			t.Fatalf("%s is never a duplicate: %v", name, got)
		}
	}
}

// The relevance horizon of an M5 zone is the window fit, and only M5 reads it.
func TestTheM5RelevanceHorizonIsPerFrame(t *testing.T) {
	f := strategyutil.ZoneFormation{Zone: structure.ZoneConfig{Major: structure.MajorConfig{RelevanceBars: 150}}, M5RelevanceBars: 130}
	if f.ZoneFor(market.M5).Major.RelevanceBars != 130 || f.ZoneFor(market.M15).Major.RelevanceBars != 150 || f.ZoneFor(market.H1).Major.RelevanceBars != 150 {
		t.Fatal("M5 reads swing_relevance_bars_m5, M15 and H1 keep swing_relevance_bars")
	}
	if (strategyutil.ZoneFormation{Zone: f.Zone}).ZoneFor(market.M5).Major.RelevanceBars != 150 {
		t.Fatal("without swing_relevance_bars_m5 M5 keeps the shared horizon")
	}
}
