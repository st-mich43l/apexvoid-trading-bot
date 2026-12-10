package htfswing

import (
	"fmt"
	"math"
	"sort"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/keylevel"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/zone"
)

// Target is one published take-profit, in view prices.
type Target struct {
	Price  float64
	R      float64
	Label  string
	Source string
	Frame  string
	// Level is the level the target sits short of.
	Level float64
}

// level is one resting objective above the entry (view prices).
type level struct {
	price  float64
	label  string
	source string
	frame  market.Timeframe
}

// candidate is a level judged as a target: its target price (short of the level), its R, and the verdict.
type candidate struct {
	level
	target float64
	r      float64
	kept   bool
	reason string
}

const (
	sourceSwingHigh  = "swing_high"
	sourceEqualHighs = "equal_highs"
	sourcePDH        = "pdh"
	sourcePWH        = "pwh"
	sourceSupply     = "supply_zone"
	sourceKeyLevel   = "keylevel"
)

// frameRank orders the frames a target may sit on: a TP2 is at H4 or higher.
func frameRank(tf market.Timeframe) int {
	switch tf {
	case market.D1:
		return 3
	case market.H4:
		return 2
	default:
		return 1
	}
}

// swept reports whether any bar of any frame the strategy reads traded above price after t: a level that was taken is not resting liquidity any more. With
// view.asOf set, only bars that opened before it count: the targets of a setup are judged as of its M30 trigger, so a level the run after the trigger takes is still
// the target price had to reach (and is how ran_away sees that price got there first).
func (v *view) swept(price float64, after int64) bool {
	for _, f := range []*frame{v.m5, v.m30, v.h4, v.d1} {
		for i := len(f.bars) - 1; i >= 0 && f.bars[i].Time > after; i-- {
			if v.asOf > 0 && f.bars[i].Time >= v.asOf {
				continue
			}
			if f.bars[i].High > price {
				return true
			}
		}
	}
	return false
}

// poolLevel maps a real-market price of a published pool/zone/level into the view.
func (v *view) in(p float64) float64 { return v.sign * p }

// resting returns every unswept objective above price in the view: unswept swing highs of M30, H4 and D1, equal-high pools, the previous day's and the
// previous week's high, opposing H4 zones (the proximal edge) and the H4/D1 reaction round levels. Prices are view prices.
func (v *view) resting(above float64) []level {
	var out []level
	add := func(l level) {
		if l.price > above {
			out = append(out, l)
		}
	}
	name := func(side string, price float64) string { return fmt.Sprintf("%s %.2f", side, v.out(price)) }
	for _, f := range []*frame{v.m30, v.h4, v.d1} {
		for _, sw := range f.swingsOf(structure.SwingHigh) {
			price := float64(sw.Price)
			if price <= above || v.swept(price, sw.Time) {
				continue
			}
			side := "swing high"
			if !v.buy {
				side = "swing low"
			}
			add(level{price: price, label: fmt.Sprintf("%s %s", f.tf, name(side, price)), source: sourceSwingHigh, frame: f.tf})
		}
	}
	// Equal highs (equal lows for a SELL) the engine already clusters, per frame.
	for _, tf := range []market.Timeframe{market.M30, market.H4, market.D1} {
		tc := timeframeContext(v.ctx, tf)
		if tc == nil {
			continue
		}
		for _, pool := range tc.Liquidity.Pools {
			if pool.SweptAt != nil {
				continue
			}
			var price float64
			switch {
			case v.buy && pool.Source == "equal_high":
				price = float64(pool.High)
			case !v.buy && pool.Source == "equal_low":
				price = v.in(float64(pool.Low))
			default:
				continue
			}
			if price <= above || v.swept(price, pool.CreatedAt) {
				continue
			}
			side := "equal highs"
			if !v.buy {
				side = "equal lows"
			}
			add(level{price: price, label: fmt.Sprintf("%s %s", tf, name(side, price)), source: sourceEqualHighs, frame: tf})
		}
	}
	// Previous day's and previous week's high (low for a SELL) from the closed D1 bars.
	if n := len(v.d1.bars); n > 0 {
		prev := v.d1.bars[n-1]
		pdh, pwh := "PDH", "PWH"
		if !v.buy {
			pdh, pwh = "PDL", "PWL"
		}
		if !v.swept(prev.High, prev.Time) {
			add(level{price: prev.High, label: name("D1 "+pdh, prev.High), source: sourcePDH, frame: market.D1})
		}
		if high, at, ok := previousWeekHigh(v.d1); ok && !v.swept(high, at) {
			add(level{price: high, label: name("D1 "+pwh, high), source: sourcePWH, frame: market.D1})
		}
	}
	// Opposing H4 structure: the proximal edge of every live supply zone or order block (demand for a SELL).
	if tc := timeframeContext(v.ctx, market.H4); tc != nil {
		for _, z := range tc.Zones.Zones {
			if !opposing(z, v.buy) {
				continue
			}
			price := z.Low
			if !v.buy {
				price = market.Price(v.in(float64(z.High)))
			}
			if float64(price) <= above {
				continue
			}
			add(level{price: float64(price), label: fmt.Sprintf("H4 %s zone %.2f", z.Kind, v.out(float64(price))), source: sourceSupply, frame: market.H4})
		}
	}
	// Major key levels: round handles with a reaction on H4 and D1.
	for _, tf := range []market.Timeframe{market.H4, market.D1} {
		tc := timeframeContext(v.ctx, tf)
		if tc == nil {
			continue
		}
		for _, l := range tc.KeyLevel.Levels {
			if l.Kind != keylevel.KindRound || l.Touches < 2 {
				continue
			}
			price := v.in(float64(l.Price))
			if price <= above || v.swept(price, l.AnchorTime) {
				continue
			}
			add(level{price: price, label: fmt.Sprintf("%s round %.2f", tf, v.out(price)), source: sourceKeyLevel, frame: tf})
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].price != out[j].price {
			return out[i].price < out[j].price
		}
		return out[i].label < out[j].label
	})
	return out
}

// opposing is a live supply zone or order block against the trade (demand or order block for a SELL). Fair-value gaps and the other derived kinds carry a side too,
// but they are not structure to aim for or be stopped by: a pullback into a demand leaves bearish gaps all the way down.
func opposing(z zone.Zone, buy bool) bool {
	if z.State == zone.StateMitigated || z.State == zone.StateInvalidated {
		return false
	}
	if z.Kind != zone.KindSupply && z.Kind != zone.KindDemand && z.Kind != zone.KindOrderBlock {
		return false
	}
	if buy {
		return z.Side == zone.Supply
	}
	return z.Side == zone.Demand
}

// previousWeekHigh is the highest high of the week before the week of the latest closed D1 bar, and the open time of the bar that made it. Weeks are Monday to
// Friday; the broker's trading day rolls at 21:00 or 22:00 UTC, so a D1 bar's week is that of its open shifted by three hours.
func previousWeekHigh(f *frame) (float64, int64, bool) {
	const week, shift, mondayEpoch = int64(7 * 86400), int64(3 * 3600), int64(4 * 86400)
	key := func(t int64) int64 { return (t + shift - mondayEpoch) / week }
	if len(f.bars) == 0 {
		return 0, 0, false
	}
	current := key(f.bars[len(f.bars)-1].Time)
	high, at, found := math.Inf(-1), int64(0), false
	for _, b := range f.bars {
		if key(b.Time) == current-1 && b.High > high {
			high, at, found = b.High, b.Time, true
		}
	}
	return high, at, found
}

// d1Draw is the nearest unswept D1 liquidity beyond price (a D1 swing high, equal highs, the previous day's or week's high).
func (v *view) d1Draw(price float64) (level, bool) {
	best, found := level{}, false
	for _, l := range v.resting(price) {
		if l.frame != market.D1 || l.source == sourceSupply || l.source == sourceKeyLevel {
			continue
		}
		if !found || l.price < best.price {
			best, found = l, true
		}
	}
	return best, found
}

// buildTargets chooses the technical targets of an entry and judges every candidate. R is measured from the worst entry: the proximal edge, whose stop distance is the largest of the entry band (the denominator a fixed-risk size must use), so a target's room is never overstated.
// It returns the targets (TP1, a TP2 at H4 or higher, and the D1 draw when beyond), every candidate with its verdict, and a refusal reason.
func (s *Strategy) buildTargets(v *view, e entryZone, m30ATR float64) ([]Target, []candidate, string) {
	frontrun := s.cfg.TargetFrontrunM30ATR * m30ATR
	var cands []candidate
	for _, l := range v.resting(e.high) {
		c := candidate{level: l, target: l.price - frontrun}
		c.r = (c.target - e.high) / e.stopDistance
		switch {
		case c.target <= e.high:
			c.reason = "behind_entry"
		case c.r < s.cfg.MinTP1R:
			c.reason = "below_min_tp1_r"
		}
		cands = append(cands, c)
	}
	// Merge candidates closer than merge_r (in R) into the lower one.
	var lastKept *candidate
	for i := range cands {
		c := &cands[i]
		if c.reason != "" {
			continue
		}
		if lastKept != nil && c.r-lastKept.r < s.cfg.MergeR {
			c.reason = "merged_into:" + lastKept.label
			continue
		}
		c.kept = true
		lastKept = c
	}
	var kept []*candidate
	for i := range cands {
		if cands[i].kept {
			kept = append(kept, &cands[i])
		}
	}
	if len(kept) == 0 {
		return nil, cands, ReasonInsufficientRoom
	}
	asTarget := func(c *candidate) Target {
		return Target{Price: c.target, R: c.r, Label: c.label, Source: c.source, Frame: string(c.frame), Level: c.price}
	}
	targets := []Target{asTarget(kept[0])}
	for _, c := range kept[1:] {
		if frameRank(c.frame) >= 2 {
			targets = append(targets, asTarget(c))
			break
		}
	}
	if draw, ok := v.d1Draw(v.d1.last().Close); ok {
		price := draw.price - frontrun
		if price > targets[len(targets)-1].Price {
			r := (price - e.high) / e.stopDistance
			if r >= s.cfg.MinTP1R {
				targets = append(targets, Target{Price: price, R: r, Label: draw.label, Source: draw.source, Frame: string(draw.frame), Level: draw.price})
				for i := range cands {
					if cands[i].price == draw.price && cands[i].label == draw.label && !cands[i].kept {
						cands[i].kept, cands[i].reason = true, "d1_draw"
					}
				}
			}
		}
	}
	if len(targets) > 3 {
		targets = targets[:3]
	}
	if targets[len(targets)-1].R < s.cfg.MinFinalR {
		return targets, cands, ReasonInsufficientRoom
	}
	// An opposing H4 supply zone (demand for a SELL) between the entry and the first target is a hurdle the first target would have to cross. An order block is a
	// target level, not a hurdle.
	if tc := timeframeContext(v.ctx, market.H4); tc != nil {
		for _, z := range tc.Zones.Zones {
			if !opposing(z, v.buy) || z.Kind == zone.KindOrderBlock {
				continue
			}
			prox := float64(z.Low)
			if !v.buy {
				prox = v.in(float64(z.High))
			}
			if prox > e.high && prox < targets[0].Price {
				return targets, cands, ReasonH4SupplyBeforeTP1
			}
		}
	}
	return targets, cands, ""
}
