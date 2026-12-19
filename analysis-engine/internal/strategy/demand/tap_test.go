package demand

import (
	"math"
	"testing"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// PR-SD1: publish_on: tap. Each condition of a tapped zone, one at a time, on one swing demand zone found on M15.

const h1Step = int64(3600)

type tapCase struct {
	s    *Strategy
	in   instance
	view *view
}

// newTapCase is the fixture zone tapped by the latest M5 bar, with `h1` as the context frame.
func newTapCase(t *testing.T, h1 func(structLow, structHigh float64) *analysiscontext.LegacyFrame) tapCase {
	t.Helper()
	s := swingStrategy(structure.StrengthModerate)
	s.cfg.PublishOn, s.cfg.MaximumZoneTouches = publishOnTap, 0
	s.cfg.RequireDepartureBreak, s.cfg.RequireHTFLocation, s.cfg.RequireHTFTrendOrNesting, s.cfg.M5RequiresParent = true, true, true, true
	s.cfg.MinimumTargetR, s.cfg.FallbackTargetR, s.cfg.RoomRiskPips, s.cfg.InvalidationBufferATR = 2, 3, 1, 0.2

	frame, _ := majorDemandFrame()
	found, _, _ := readWith(t, s, frame)
	if len(found) != 1 {
		t.Fatalf("setup: %d zones", len(found))
	}
	in := found[0]
	in.TouchableFrom = 0
	low, high := in.structural()

	start := frame.Bars[len(frame.Bars)-1].Time + frameStep
	var bars []market.Candle
	for i := 0; i < 10; i++ {
		bars = append(bars, market.Candle{Time: start + int64(i)*300, Open: high + 1, High: high + 1.2, Low: high + 0.8, Close: high + 1})
	}
	bars = append(bars, market.Candle{Time: start + 3000, Open: high + 1, High: high + 1, Low: high - 0.1, Close: high + 0.3}) // the tap
	atr := make([]float64, len(bars))
	for i := range atr {
		atr[i] = 1
	}
	exec := &analysiscontext.LegacyFrame{Bars: bars, ATR: atr}
	ctx := &analysiscontext.MarketContext{
		Timeframes: map[market.Timeframe]*analysiscontext.TimeframeContext{market.H1: {Legacy: h1(low, high)}},
		Legacy:     &analysiscontext.LegacyRead{},
	}
	return tapCase{s: s, in: in, view: &view{market: ctx, frame: exec, cfg: &s.cfg, price: high + 0.3, atr: 1, atrKnown: true}}
}

func (c tapCase) decide() (*decision, []string) {
	var reasons []string
	d := c.s.tap(c.view, newTapContext(c.view.market, c.view.frame.Bars), c.in, func(r string) { reasons = append(reasons, r) })
	return d, reasons
}

// h1Range is an H1 frame that swung from low to high and sits between them, trending as told. It holds no demand zone of its own.
func h1Range(low, high float64, trend string) *analysiscontext.LegacyFrame {
	mid := (low + high) / 2
	path := []float64{mid, mid, mid, (mid + low) / 2, low, (mid + low) / 2, mid, (mid + high) / 2, high, (mid + high) / 2, mid, mid, mid}
	frame := &analysiscontext.LegacyFrame{Structure: trend}
	previous := mid
	for i, price := range path {
		candle := market.Candle{Time: 1_790_000_000 + int64(i)*h1Step, Open: previous, High: math.Max(previous, price), Low: math.Min(previous, price), Close: price}
		frame.Bars, frame.ATR = append(frame.Bars, candle), append(frame.ATR, 1)
		previous = price
	}
	return frame
}

func discount(trend string) func(float64, float64) *analysiscontext.LegacyFrame {
	return func(low, high float64) *analysiscontext.LegacyFrame { return h1Range(low-2, high+40, trend) }
}

// h1SameZone is the fixture itself on H1: an H1 demand zone that holds the M15 one, in an H1 structure that is NOT up.
func h1SameZone(float64, float64) *analysiscontext.LegacyFrame {
	frame, _ := majorDemandFrame()
	for i := range frame.Bars {
		frame.Bars[i].Time = 1_790_000_000 + int64(i)*h1Step
	}
	frame.Structure = "down"
	return frame
}

func wantRefused(t *testing.T, c tapCase, reason string) {
	t.Helper()
	d, reasons := c.decide()
	if d != nil || len(reasons) != 1 || reasons[0] != reason {
		t.Fatalf("want refusal %q, got decision=%v reasons=%v", reason, d != nil, reasons)
	}
}

func TestATappedZoneInDiscountWithTheH1TrendPublishesTheWholeZone(t *testing.T) {
	c := newTapCase(t, discount("up"))
	d, reasons := c.decide()
	if d == nil {
		t.Fatalf("refused: %v", reasons)
	}
	low, high := c.in.structural()
	if !d.tap || d.entryLow != low || d.entryHigh != high || d.nested || d.departure == "" {
		t.Fatalf("tap decision: %+v", d)
	}
	if math.Abs(d.invalidation-(low-0.2)) > 1e-9 {
		t.Fatalf("S is the distal edge less the buffer: %v, zone low %v", d.invalidation, low)
	}
	if at := c.view.frame.Bars[len(c.view.frame.Bars)-1].Time; d.conf.TouchTime != at || d.conf.ConfirmationTime != at || d.conf.Type != "" {
		t.Fatalf("the tap is the only event, no candle pattern: %+v", d.conf)
	}
}

func TestABarThatDoesNotReachTheZoneOrClosesBeyondSIsSilent(t *testing.T) {
	for name, mutate := range map[string]func(*market.Candle, float64, float64){
		"above":    func(b *market.Candle, _, high float64) { b.Low = high + 0.1 },
		"beyond S": func(b *market.Candle, low, _ float64) { b.Low, b.Close = low-1, low-1 },
	} {
		c := newTapCase(t, discount("up"))
		low, high := c.in.structural()
		last := &c.view.frame.Bars[len(c.view.frame.Bars)-1]
		mutate(last, low, high)
		c.view.price = last.Close
		if d, reasons := c.decide(); d != nil || len(reasons) != 0 {
			t.Fatalf("%s: decision=%v reasons=%v", name, d != nil, reasons)
		}
	}
}

func TestADepartureThatDidNotBreakTheLastSwingHighIsRefused(t *testing.T) {
	c := newTapCase(t, discount("up"))
	frame := *c.in.Frame
	frame.Bars = append([]market.Candle(nil), frame.Bars...)
	frame.Bars[c.in.LegStart-1].High += 30 // a swing high the departure never closes above
	c.in.Frame = &frame
	wantRefused(t, c, refusedNoDepartureBreak)
}

func TestOnlyTheFirstReturnToAZoneTrades(t *testing.T) {
	c := newTapCase(t, discount("up"))
	c.in.Touches = 1
	wantRefused(t, c, refusedNotFresh)

	// An earlier visit on the execution frame spends the zone too, even though this is a second approach and not the zone frame's count.
	c = newTapCase(t, discount("up"))
	_, high := c.in.structural()
	c.view.frame.Bars[3].Low = high - 0.1
	wantRefused(t, c, refusedNotFresh)
}

func TestADemandZoneInPremiumIsRefused(t *testing.T) {
	c := newTapCase(t, func(low, high float64) *analysiscontext.LegacyFrame { return h1Range(low-40, high+2, "up") })
	wantRefused(t, c, refusedWrongHalf)
}

func TestAgainstTheH1TrendWithoutAnH1ZoneIsRefused(t *testing.T) {
	wantRefused(t, newTapCase(t, discount("down")), refusedAgainstHTF)
	wantRefused(t, newTapCase(t, discount("range")), refusedAgainstHTF)
}

func TestNestingInAFreshH1DemandZonePublishesAgainstTheTrend(t *testing.T) {
	c := newTapCase(t, h1SameZone)
	c.s.cfg.RequireHTFLocation = false // the fixture's own H1 range is not under test here
	d, reasons := c.decide()
	if d == nil || !d.nested {
		t.Fatalf("nested zone must publish: decision=%+v reasons=%v", d, reasons)
	}
}

func TestAnM5ZoneNeedsAHigherFrameParent(t *testing.T) {
	c := newTapCase(t, discount("up"))
	c.in.Timeframe = market.M5
	wantRefused(t, c, refusedM5Unnested)

	c = newTapCase(t, h1SameZone)
	c.in.Timeframe = market.M5
	c.s.cfg.RequireHTFLocation = false
	if d, reasons := c.decide(); d == nil {
		t.Fatalf("an M5 zone inside a fresh H1 demand zone publishes: %v", reasons)
	}
}

func TestRoomIsMeasuredInTheStopDistance(t *testing.T) {
	c := newTapCase(t, discount("up"))
	c.s.cfg.RoomRiskPips = 100_000
	wantRefused(t, c, refusedNoTargetRoom)
}

func TestH4IsBuiltFromClosedH1Buckets(t *testing.T) {
	var h1 []market.Candle
	for i := 0; i < 11; i++ { // two full buckets and three bars of a third
		h1 = append(h1, market.Candle{Time: 14400*100 + int64(i)*3600, Open: float64(i), High: float64(i) + 1, Low: float64(i) - 1, Close: float64(i) + 0.5})
	}
	got := aggregateH4(h1)
	want := []market.Candle{{Time: 1_440_000, Open: 0, High: 4, Low: -1, Close: 3.5}, {Time: 1_454_400, Open: 4, High: 8, Low: 3, Close: 7.5}}
	if len(got) != len(want) || got[0] != want[0] || got[1] != want[1] {
		t.Fatalf("%+v", got)
	}
}
