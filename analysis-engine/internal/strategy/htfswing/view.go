package htfswing

import (
	"math"
	"sort"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
)

// The detector is written once, for a BUY. A SELL is read through a mirrored view: prices are negated (market.Mirror), the kind of every swing is swapped and its
// price negated, so every "high" of the BUY code is a low of the SELL and the same rule decides both. Prices cross back to the real market through view.out
// (and view.band, which also puts a band's edges in order); times never change.

// minLayer is the weakest swing layer each frame's structure is read from: every frame from internal swings or stronger (micro fractals are noise on any of
// them). D1 and H4 were first read from intermediate swings only; on four months of real XAU D1 that layer held one swing, so no trend was ever definitive.
var minLayer = map[market.Timeframe]structure.StructureLayer{
	market.D1: structure.StructureInternal, market.H4: structure.StructureInternal,
	market.M30: structure.StructureInternal, market.M5: structure.StructureInternal,
}

// frame is one timeframe as the BUY detector reads it.
type frame struct {
	tf     market.Timeframe
	bars   []market.Candle
	swings []structure.Swing
	atr    *indicator.WilderWindow
	step   int64
	// atrSeries is the ATR aligned to bars, filled on first use (series).
	atrSeries []float64
}

type view struct {
	buy               bool
	d1, h4, m30, m5   *frame
	ctx               *analysiscontext.MarketContext
	sign              float64
	atrLen, atrWindow int
	// asOf, when set, is the time the resting levels are judged at (see swept).
	asOf int64
}

func newFrame(tc *analysiscontext.TimeframeContext, buy bool, atrLen, atrWindow int) *frame {
	if tc == nil || len(tc.Candles) == 0 {
		return nil
	}
	minutes, ok := tc.Timeframe.Minutes()
	if !ok {
		return nil
	}
	bars := tc.Candles
	swings := append([]structure.Swing(nil), tc.Structure.Swings...)
	if !buy {
		bars = market.Mirror(bars)
		for i := range swings {
			swings[i].Price = -swings[i].Price
			if swings[i].Kind == structure.SwingHigh {
				swings[i].Kind = structure.SwingLow
			} else {
				swings[i].Kind = structure.SwingHigh
			}
		}
	}
	sort.SliceStable(swings, func(i, j int) bool { return swings[i].Time < swings[j].Time })
	return &frame{tf: tc.Timeframe, bars: bars, swings: swings, atr: indicator.NewWilderWindow(bars, atrLen, atrWindow), step: int64(minutes) * 60}
}

// newView builds the BUY-oriented view of ctx for a side. It is nil when a frame the strategy needs has no closed candle yet.
func newView(ctx *analysiscontext.MarketContext, buy bool, cfg Config) *view {
	v := &view{buy: buy, ctx: ctx, sign: 1, atrLen: cfg.ATRLength, atrWindow: cfg.ATRWindowBars}
	if !buy {
		v.sign = -1
	}
	v.d1 = newFrame(ctx.Timeframes[market.D1], buy, cfg.ATRLength, cfg.ATRWindowBars)
	v.h4 = newFrame(ctx.Timeframes[market.H4], buy, cfg.ATRLength, cfg.ATRWindowBars)
	v.m30 = newFrame(ctx.Timeframes[market.M30], buy, cfg.ATRLength, cfg.ATRWindowBars)
	v.m5 = newFrame(ctx.Timeframes[market.M5], buy, cfg.ATRLength, cfg.ATRWindowBars)
	if v.d1 == nil || v.h4 == nil || v.m30 == nil || v.m5 == nil {
		return nil
	}
	return v
}

// out maps a price of the view back to the market.
func (v *view) out(p float64) float64 {
	if v.buy {
		return p
	}
	return -p
}

// band maps a band of the view back to the market with its edges in order.
func (v *view) band(low, high float64) (float64, float64) {
	a, b := v.out(low), v.out(high)
	if a > b {
		a, b = b, a
	}
	return a, b
}

func (f *frame) last() market.Candle { return f.bars[len(f.bars)-1] }

// closeTime is the close of bar i (its open plus the frame length).
func (f *frame) closeTime(i int) int64 { return f.bars[i].Time + f.step }

// firstAtOrAfter is the index of the first bar whose open time is >= t (len(bars) when none).
func (f *frame) firstAtOrAfter(t int64) int {
	return sort.Search(len(f.bars), func(i int) bool { return f.bars[i].Time >= t })
}

// indexOf is the index of the bar that opened at t, or -1.
func (f *frame) indexOf(t int64) int {
	i := f.firstAtOrAfter(t)
	if i < len(f.bars) && f.bars[i].Time == t {
		return i
	}
	return -1
}

// atrAt is the Wilder ATR as of bar i.
func (f *frame) atrAt(i int) (float64, bool) { return f.atr.At(i) }

func (f *frame) atrLast() (float64, bool) { return f.atr.At(len(f.bars) - 1) }

// highs and lows of the frame's confirmed swings that are at least the frame's minimum layer.
func (f *frame) swingsOf(kind structure.SwingKind) []structure.Swing {
	return f.swingsAtLeast(kind, minLayer[f.tf])
}

// swingsAtLeast is swingsOf with an explicit weakest layer (the H4 point of interest is the origin of a break of an INTERMEDIATE swing: the minor internal breaks of the
// rally after a setup must not move it).
func (f *frame) swingsAtLeast(kind structure.SwingKind, min structure.StructureLayer) []structure.Swing {
	var out []structure.Swing
	for _, s := range f.swings {
		if s.Kind == kind && s.Layer >= min {
			out = append(out, s)
		}
	}
	return out
}

// breakEvent is a close of a bar through a confirmed swing.
type breakEvent struct {
	level     float64
	levelTime int64
	index     int
	time      int64
}

// breaksUp lists, for every confirmed swing high of the frame, the first close above it after the swing was known, in bar order. A bar that closes through
// several swing highs is one event, at the highest of them.
func (f *frame) breaksUp() []breakEvent { return f.breaksUpAt(minLayer[f.tf]) }

func (f *frame) breaksUpAt(min structure.StructureLayer) []breakEvent {
	byBar := map[int]breakEvent{}
	for _, s := range f.swingsAtLeast(structure.SwingHigh, min) {
		start := f.firstAtOrAfter(s.ConfirmedAt) + 1
		for j := start; j < len(f.bars); j++ {
			if f.bars[j].Close > float64(s.Price) {
				if cur, ok := byBar[j]; !ok || float64(s.Price) > cur.level {
					byBar[j] = breakEvent{level: float64(s.Price), levelTime: s.Time, index: j, time: f.bars[j].Time}
				}
				break
			}
		}
	}
	return sortedEvents(byBar)
}

// breaksDown is the same for confirmed swing lows closed below.
func (f *frame) breaksDown() []breakEvent { return f.breaksDownAt(minLayer[f.tf]) }

func (f *frame) breaksDownAt(min structure.StructureLayer) []breakEvent {
	byBar := map[int]breakEvent{}
	for _, s := range f.swingsAtLeast(structure.SwingLow, min) {
		start := f.firstAtOrAfter(s.ConfirmedAt) + 1
		for j := start; j < len(f.bars); j++ {
			if f.bars[j].Close < float64(s.Price) {
				if cur, ok := byBar[j]; !ok || float64(s.Price) < cur.level {
					byBar[j] = breakEvent{level: float64(s.Price), levelTime: s.Time, index: j, time: f.bars[j].Time}
				}
				break
			}
		}
	}
	return sortedEvents(byBar)
}

func sortedEvents(byBar map[int]breakEvent) []breakEvent {
	out := make([]breakEvent, 0, len(byBar))
	for _, e := range byBar {
		out = append(out, e)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].index < out[j].index })
	return out
}

// lowestLow is the index of the bar with the lowest low in bars[from..to] (inclusive), -1 when the range is empty.
func (f *frame) lowestLow(from, to int) int {
	best := -1
	for i := maxInt(from, 0); i <= to && i < len(f.bars); i++ {
		if best < 0 || f.bars[i].Low < f.bars[best].Low {
			best = i
		}
	}
	return best
}

func (f *frame) highestHigh(from, to int) float64 {
	h := math.Inf(-1)
	for i := maxInt(from, 0); i <= to && i < len(f.bars); i++ {
		h = math.Max(h, f.bars[i].High)
	}
	return h
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}

// series is the frame's ATR as a slice aligned to its bars, as structure.FormSwingZonesDetailed reads it: where a bar has no ATR yet the nearest valid value is
// used (the first valid one before the series warms up, the last valid one after a gap), so the zone code never sees a zero or a NaN.
func (f *frame) series() []float64 {
	if f.atrSeries != nil {
		return f.atrSeries
	}
	out := make([]float64, len(f.bars))
	firstValid := 0.0
	for i := range f.bars {
		if v, ok := f.atr.At(i); ok {
			firstValid = v
			break
		}
	}
	prev := firstValid
	for i := range f.bars {
		if v, ok := f.atr.At(i); ok {
			prev = v
		}
		out[i] = prev
	}
	f.atrSeries = out
	return out
}
