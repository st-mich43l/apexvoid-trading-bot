package shockretest

import (
	"math"
	"sort"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

const m5Seconds = int64(300)

// Input is the closed-candle data one evaluation reads, oldest first.
type Input struct {
	M5 []market.Candle
	// Frames are the closed candles of the structure frames above M5 (cfg.StructureTimeframes), oldest first; a listed frame with none is not read.
	Frames map[market.Timeframe][]market.Candle
}

// Detect evaluates the Shock Retest thesis as of the last candle: a volatility shock, a settle, the first pullback into the 50 to 61.8 percent
// retracement of the leg, rejected in the shock direction.
func Detect(cfg Config, in Input) Analysis { return DetectAsOf(cfg, in, len(in.M5)-1) }

// DetectAsOf is Detect as of index asOf: candles after it are never read.
func DetectAsOf(cfg Config, in Input, asOf int) Analysis {
	var out Analysis
	if asOf < 0 || asOf >= len(in.M5) {
		out.Rejections = append(out.Rejections, Rejection{Reason: ReasonInvalidCandles})
		return out
	}
	m5 := in.M5[:asOf+1]
	out.EvaluatedAt = m5[asOf].Time + m5Seconds
	if !market.ValidSeries(m5) {
		out.Rejections = append(out.Rejections, Rejection{Reason: ReasonInvalidCandles})
		return out
	}
	atr := indicator.NewWilderWindow(m5, cfg.ATRLength, cfg.ATRWindowBars)
	if !atr.Enough() {
		out.Rejections = append(out.Rejections, Rejection{Reason: ReasonInsufficientM5History})
		return out
	}
	frames := cfg.StructureTimeframes
	if len(frames) == 0 {
		frames = []market.Timeframe{market.M5}
	}
	mirrored := market.Mirror(m5)
	for _, tf := range frames {
		if tf != market.M5 {
			detectFrame(cfg, tf, in.Frames[tf], m5, mirrored, asOf, atr, &out)
			continue
		}
		up, down := shocks(cfg, m5, atr), shocks(cfg, mirrored, atr)
		out.Shocks += len(up) + len(down)
		for _, side := range []struct {
			dir          market.Direction
			sign         float64
			bars         []market.Candle
			own, counter []shock
		}{{market.Buy, 1, m5, up, down}, {market.Sell, -1, mirrored, down, up}} {
			d := &detector{cfg: cfg, dir: side.dir, sign: side.sign, m5: m5, ob: side.bars, atr: atr, asOf: asOf, out: &out, frame: market.M5}
			d.run(side.own, side.counter)
		}
	}
	sort.SliceStable(out.Setups, func(i, j int) bool {
		if out.Setups[i].ConfirmedAt != out.Setups[j].ConfirmedAt {
			return out.Setups[i].ConfirmedAt > out.Setups[j].ConfirmedAt
		}
		return out.Setups[i].Direction < out.Setups[j].Direction
	})
	return out
}

// shock is a volatility shock in the bullish orientation: a single wide, decisive candle, or two consecutive bullish candles whose combined leg is
// wide. start is the first candle of the leg (its open is the origin), end the candle that completes it.
type shock struct{ start, end int }

// shocks lists the shocks of an oriented series. The ATR yardstick is measured on the window BEFORE the shock, so a shock never inflates its own
// threshold. Mirroring leaves true ranges unchanged, so one ATR serves both orientations.
func shocks(cfg Config, bars []market.Candle, atr *indicator.WilderWindow) []shock {
	var out []shock
	for i := 1; i < len(bars); i++ {
		c := bars[i]
		if !(c.Close > c.Open) {
			continue
		}
		if i >= 2 && bars[i-1].Close > bars[i-1].Open {
			if before, ok := atr.At(i - 2); ok && bars[i].Close-bars[i-1].Open >= cfg.ShockLegATR*before {
				out = append(out, shock{start: i - 1, end: i})
				continue
			}
		}
		if before, ok := atr.At(i - 1); ok && c.Range() >= cfg.ShockRangeATR*before && c.BodyRatio() >= cfg.MinimumShockBodyRatio {
			out = append(out, shock{start: i, end: i})
		}
	}
	return out
}

type detector struct {
	cfg    Config
	dir    market.Direction
	sign   float64
	m5, ob []market.Candle
	atr    *indicator.WilderWindow
	asOf   int
	out    *Analysis
	// frame is the structure frame of this run (M5 for v2's path). For a frame above M5, fob is its oriented closed series, fatr its ATR and period its bar length
	// in seconds; the retest below is always read on ob (M5, oriented) with atr (the M5 ATR).
	frame  market.Timeframe
	fob    []market.Candle
	fatr   *indicator.WilderWindow
	period int64
}

func (d *detector) reject(reason string, at int) {
	r := Rejection{Reason: reason, Direction: d.dir, Frame: d.frame}
	if at >= 0 && at < len(d.m5) {
		r.At = d.m5[at].Time
	}
	d.out.Rejections = append(d.out.Rejections, r)
}

func (d *detector) barsBetween(from, to int) int {
	return int((d.m5[to].Time - d.m5[from].Time) / m5Seconds)
}

// run follows the episodes of this orientation. A shock that continues an earlier one before its pullback extends the same leg (the origin stays
// the first candle's open, the settle restarts); a shock of the opposite direction before the confirmation ends the episode.
func (d *detector) run(own, counter []shock) {
	counterEnds := map[int]bool{}
	for _, s := range counter {
		counterEnds[s.end] = true
	}
	ownByEnd := map[int]shock{}
	for _, s := range own {
		ownByEnd[s.end] = s
	}
	consumed := -1
	for _, sh := range own {
		if sh.end <= consumed {
			continue
		}
		consumed = d.episode(sh, ownByEnd, counterEnds)
	}
}

// episode runs one shock to its outcome and returns the last candle index it used.
func (d *detector) episode(sh shock, ownByEnd map[int]shock, counterEnds map[int]bool) int {
	cfg := d.cfg
	origin, extreme := d.ob[sh.start].Open, d.ob[sh.start].High
	for k := sh.start; k <= sh.end; k++ {
		extreme = math.Max(extreme, d.ob[k].High)
	}
	legBefore, _ := d.atr.At(sh.start - 1)
	shockEnd := sh.end
	settleEnd := shockEnd + cfg.SettleBars
	first := -1
	retestLow := math.Inf(1)
	for j := shockEnd + 1; j <= d.asOf; j++ {
		if counterEnds[j] {
			d.reject(ReasonCounterShock, j)
			return j
		}
		c := d.ob[j]
		if next, isShock := ownByEnd[j]; isShock && first < 0 {
			// The leg continues: it is one move, not two.
			for k := next.start; k <= next.end; k++ {
				extreme = math.Max(extreme, d.ob[k].High)
			}
			shockEnd, settleEnd = j, j+cfg.SettleBars
			continue
		}
		if j <= settleEnd {
			extreme = math.Max(extreme, c.High)
			continue
		}
		leg := extreme - origin
		bandHigh, bandLow := extreme-RetracementNear*leg, extreme-RetracementFar*leg
		if d.barsBetween(shockEnd, j)-cfg.SettleBars > cfg.RetestMaxBars && first < 0 {
			d.reject(ReasonNoRetest, shockEnd)
			return j
		}
		if c.Close < extreme-RetracementDead*leg {
			d.reject(ReasonRetestTooDeep, j)
			return j
		}
		if first < 0 {
			if c.Low > bandHigh {
				extreme = math.Max(extreme, c.High) // no pullback yet: the leg is still extending
				continue
			}
			first = j
		}
		retestLow = math.Min(retestLow, c.Low)
		wick := c.Close > c.Open && c.LowerWickRatio() >= cfg.MinimumWickRatio
		engulf := j > 0 && d.ob[j-1].Close < d.ob[j-1].Open && c.Close > c.Open && c.Close >= d.ob[j-1].Open && c.Open <= d.ob[j-1].Close
		if wick || engulf || cfg.CandleConfirmationOptional && j == first {
			d.confirm(confirmed{start: sh.start, shockEnd: shockEnd, originTime: d.m5[sh.start].Time, shockTime: d.m5[shockEnd].Time, origin: origin, extreme: extreme, atrBefore: legBefore, first: first, at: j, bandLow: bandLow, bandHigh: bandHigh, retestLow: retestLow, wick: wick, engulf: engulf})
			return j
		}
		if j > first {
			d.reject(ReasonRetestNotRejected, j)
			return j
		}
	}
	if first < 0 && d.barsBetween(shockEnd, d.asOf)-cfg.SettleBars > cfg.RetestMaxBars {
		d.reject(ReasonNoRetest, shockEnd)
	}
	return d.asOf
}

// confirmed is a pullback that rejected: the leg, the band, the retest and the rejecting candle.
type confirmed struct {
	start, shockEnd, first, at                               int
	origin, extreme, atrBefore, bandLow, bandHigh, retestLow float64
	wick, engulf                                             bool
	// originTime and shockTime are the open times of the leg's first candle and of the candle that completed it, on the structure frame the shock was found on.
	originTime, shockTime int64
}

// confirm builds the setup of a confirmed retest if it is fresh, and refuses it with its exact reason when a rule does.
func (d *detector) confirm(c confirmed) {
	if d.barsBetween(c.at, d.asOf) > d.cfg.ConfirmationMaxAgeBars {
		return // aged out: the confirmation is not a live observation any more
	}
	atrC, ok := d.atr.At(c.at)
	if !ok {
		d.reject(ReasonATRUnavailable, c.at)
		return
	}
	pip := d.cfg.PipSize
	// v2: the stop sits behind the retest's own rejection extreme, never inside the band: when the retest's lowest low is above the band's far edge
	// (61.8 percent) the far edge is the anchor. The leg origin is no longer used (a stop behind it made the reward:risk below 1 by construction).
	floor := math.Min(c.retestLow, c.bandLow)
	buffer := strategyutil.NoiseThreshold(d.cfg.StopBufferATR, atrC, d.cfg.StopBufferSpreadMultiple, d.cfg.SpreadPips*pip)
	// Nothing since the confirmation may have invalidated the thesis: ANY trade through the swing the stop sits behind.
	for k := c.at + 1; k <= d.asOf; k++ {
		if d.ob[k].Low < floor {
			d.reject(ReasonInvalidatedAfterConfirm, c.at)
			return
		}
	}
	stop := floor - buffer
	// v3 (S5): the retracement band (50 to 61.8 percent of the leg) is narrower than the instrument's minimum entry zone on XAU. Its distal edge is moved out to the
	// minimum (the proximal edge stays), the stop stays beyond the retest extreme and beyond the widened band (only ever outward), and the result is fitted with the
	// instrument stop budget: a stop beyond the cap is cut by a deeper entry or refused, never compressed. The retracement band itself stays the setup's structure.
	bandLow, bandHigh := c.bandLow, c.bandHigh
	widened, budgetCode := false, ""
	if d.cfg.WidenToMinimumZone {
		bandLow, bandHigh, stop = strategyutil.WidenBandToMinimum(market.Buy, bandLow, bandHigh, stop, d.cfg.EntryMinimumWidthPips, pip, buffer)
		widened = bandLow != c.bandLow
		if d.cfg.StopBudget.Active() {
			fLow, fHigh, code, ok := d.cfg.StopBudget.Fit(market.Buy, bandLow, bandHigh, stop)
			if !ok || d.cfg.EntryMinimumWidthPips > 0 && (fHigh-fLow)/pip < d.cfg.EntryMinimumWidthPips-1e-6 {
				d.reject(ReasonRiskExceedsEnvelope, c.at)
				return
			}
			bandLow, bandHigh, budgetCode = fLow, fHigh, code
		}
	}
	if d.ob[d.asOf].Close < bandLow {
		d.reject(ReasonPriceThroughEntry, c.at)
		return
	}
	if !(stop < bandLow) {
		d.reject(ReasonInvalidStopGeometry, c.at)
		return
	}
	leg := c.extreme - c.origin
	risk := bandHigh - stop
	// The target is the shock extreme when it is at least minimum_target_r x risk away; otherwise the 1.272 extension of the leg when that is; else no room.
	target, kind := c.extreme, TargetShockExtreme
	if !(target-bandHigh >= d.cfg.MinimumTargetR*risk) {
		target, kind = c.origin+ExtensionTarget*leg, TargetShockExtension1272
	}
	reward := target - bandHigh
	if !(reward > 0) || reward < d.cfg.MinimumTargetR*risk {
		d.reject(ReasonNoTargetRoom, c.at)
		return
	}
	for k := c.at; k <= d.asOf; k++ {
		if d.ob[k].High >= target {
			d.reject(ReasonTargetAlreadyReached, c.at)
			return
		}
	}
	setup := Setup{
		Direction: d.dir, Frame: d.frame, OriginTime: c.originTime, ShockTime: c.shockTime, Origin: c.origin, Extreme: c.extreme,
		RetestTime: d.m5[c.first].Time, ConfirmedAt: d.m5[c.at].Time, ConfirmationAge: d.barsBetween(c.at, d.asOf),
		EntryLow: bandLow, EntryHigh: bandHigh, RetracementLow: c.bandLow, RetracementHigh: c.bandHigh, WidenedToMinimum: widened, BudgetCode: budgetCode, Stop: stop, Target: target, TargetKind: kind, M5ATR: atrC,
		StopBufferPips: buffer / pip, StopBufferATR: buffer / atrC,
		RiskPips: risk / pip, RewardPips: reward / pip, TechnicalRR: reward / risk,
		WickRejection: c.wick, Engulfing: c.engulf && !c.wick, RejectionWick: d.ob[c.at].LowerWickRatio(),
		Retracement: (c.extreme - c.retestLow) / leg, RetestExtreme: c.retestLow,
	}
	if c.atrBefore > 0 {
		setup.LegATR = leg / c.atrBefore
	}
	d.out.Setups = append(d.out.Setups, d.toOriginal(setup))
}

// toOriginal reflects a setup built in the bullish orientation back to the requested direction.
func (d *detector) toOriginal(s Setup) Setup {
	if d.sign > 0 {
		return s
	}
	s.EntryLow, s.EntryHigh = -s.EntryHigh, -s.EntryLow
	s.RetracementLow, s.RetracementHigh = -s.RetracementHigh, -s.RetracementLow
	s.Stop, s.Target = -s.Stop, -s.Target
	s.Origin, s.Extreme = -s.Origin, -s.Extreme
	s.RetestExtreme = -s.RetestExtreme
	return s
}

// detectFrame reads the shocks of one structure frame above M5 (its own closed bars and its own ATR) and follows each to its first retest on M5. The frame's bars
// are taken as closed at the close of the last M5 bar, never later, and nothing after asOf is read, so the result is a pure function of the history up to it.
func detectFrame(cfg Config, tf market.Timeframe, frame, m5, m5Mirrored []market.Candle, asOf int, atr5 *indicator.WilderWindow, out *Analysis) {
	minutes, known := tf.Minutes()
	if !known || len(frame) == 0 {
		return
	}
	period := int64(minutes) * 60
	limit := m5[asOf].Time + m5Seconds
	n := sort.Search(len(frame), func(i int) bool { return frame[i].Time+period > limit })
	closed := frame[:n]
	if len(closed) == 0 || !market.ValidSeries(closed) {
		out.Rejections = append(out.Rejections, Rejection{Reason: ReasonInvalidCandles, Frame: tf})
		return
	}
	fatr := indicator.NewWilderWindow(closed, cfg.ATRLength, cfg.ATRWindowBars)
	if !fatr.Enough() {
		out.Rejections = append(out.Rejections, Rejection{Reason: ReasonInsufficientFrame, Frame: tf})
		return
	}
	mirrored := market.Mirror(closed)
	up, down := shocks(cfg, closed, fatr), shocks(cfg, mirrored, fatr)
	out.Shocks += len(up) + len(down)
	for _, side := range []struct {
		dir          market.Direction
		sign         float64
		fob, ob      []market.Candle
		own, counter []shock
	}{{market.Buy, 1, closed, m5, up, down}, {market.Sell, -1, mirrored, m5Mirrored, down, up}} {
		d := &detector{cfg: cfg, dir: side.dir, sign: side.sign, m5: m5, ob: side.ob, atr: atr5, asOf: asOf, out: out, frame: tf, fob: side.fob, fatr: fatr, period: period}
		d.runFrame(side.own, side.counter)
	}
}

// runFrame follows the episodes of this orientation for a structure frame above M5; the shock closes are keyed by the instant the frame bar closed, which is also the
// close of an M5 bar.
func (d *detector) runFrame(own, counter []shock) {
	counterCloses := map[int64]bool{}
	for _, s := range counter {
		counterCloses[d.fob[s.end].Time+d.period] = true
	}
	ownByClose := map[int64]shock{}
	for _, s := range own {
		ownByClose[d.fob[s.end].Time+d.period] = s
	}
	var consumed int64
	for _, sh := range own {
		closeT := d.fob[sh.end].Time + d.period
		// The pullback and its rejection are read on M5: a shock that closed before the first M5 bar of the window can not be followed (its settle, its extension and
		// its retest are not in the window), so it is not an episode of this evaluation.
		if closeT <= consumed || closeT < d.m5[0].Time {
			continue
		}
		consumed = d.frameEpisode(sh, ownByClose, counterCloses)
	}
}

// frameEpisode is episode for a shock found on the structure frame: the leg and its ATR are the frame's, the settle and the retest window count frame bars (converted to
// time), and the pullback, the rejection and the extension of the leg are read on M5 bars. It returns the close time of the last M5 bar it used.
func (d *detector) frameEpisode(sh shock, ownByClose map[int64]shock, counterCloses map[int64]bool) int64 {
	cfg := d.cfg
	origin, extreme := d.fob[sh.start].Open, d.fob[sh.start].High
	for k := sh.start; k <= sh.end; k++ {
		extreme = math.Max(extreme, d.fob[k].High)
	}
	legBefore, _ := d.fatr.At(sh.start - 1)
	originTime, shockTime := d.fob[sh.start].Time, d.fob[sh.end].Time
	shockClose := shockTime + d.period
	settleEnd := shockClose + int64(cfg.SettleBars)*d.period
	first := -1
	retestLow := math.Inf(1)
	from := sort.Search(len(d.m5), func(i int) bool { return d.m5[i].Time >= shockClose })
	for j := from; j <= d.asOf; j++ {
		closeJ := d.m5[j].Time + m5Seconds
		if counterCloses[closeJ] && closeJ > shockClose {
			d.reject(ReasonCounterShock, j)
			return closeJ
		}
		c := d.ob[j]
		if next, isShock := ownByClose[closeJ]; isShock && first < 0 && closeJ > shockClose {
			// The leg continues: it is one move, not two.
			for k := next.start; k <= next.end; k++ {
				extreme = math.Max(extreme, d.fob[k].High)
			}
			shockTime = d.fob[next.end].Time
			shockClose, settleEnd = closeJ, closeJ+int64(cfg.SettleBars)*d.period
			continue
		}
		if closeJ <= settleEnd {
			extreme = math.Max(extreme, c.High)
			continue
		}
		leg := extreme - origin
		bandHigh, bandLow := extreme-RetracementNear*leg, extreme-RetracementFar*leg
		if int((d.m5[j].Time-shockTime)/d.period)-cfg.SettleBars > cfg.RetestMaxBars && first < 0 {
			d.reject(ReasonNoRetest, from)
			return closeJ
		}
		if c.Close < extreme-RetracementDead*leg {
			d.reject(ReasonRetestTooDeep, j)
			return closeJ
		}
		if first < 0 {
			if c.Low > bandHigh {
				extreme = math.Max(extreme, c.High) // no pullback yet: the leg is still extending
				continue
			}
			first = j
		}
		retestLow = math.Min(retestLow, c.Low)
		wick := c.Close > c.Open && c.LowerWickRatio() >= cfg.MinimumWickRatio
		engulf := j > 0 && d.ob[j-1].Close < d.ob[j-1].Open && c.Close > c.Open && c.Close >= d.ob[j-1].Open && c.Open <= d.ob[j-1].Close
		if wick || engulf || cfg.CandleConfirmationOptional && j == first {
			d.confirm(confirmed{start: from, shockEnd: from, originTime: originTime, shockTime: shockTime, origin: origin, extreme: extreme, atrBefore: legBefore, first: first, at: j, bandLow: bandLow, bandHigh: bandHigh, retestLow: retestLow, wick: wick, engulf: engulf})
			return closeJ
		}
		if j > first {
			d.reject(ReasonRetestNotRejected, j)
			return closeJ
		}
	}
	if first < 0 && from <= d.asOf && int((d.m5[d.asOf].Time-shockTime)/d.period)-cfg.SettleBars > cfg.RetestMaxBars {
		d.reject(ReasonNoRetest, from)
	}
	return d.m5[d.asOf].Time + m5Seconds
}
