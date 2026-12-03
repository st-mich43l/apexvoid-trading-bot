package confluencezone

import (
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structuralconfluence"
)

func fact(id, source, side string, low, high float64, atom string) structuralconfluence.Fact {
	return structuralconfluence.Fact{ID: id, Source: source, Side: side, Low: low, High: high, Verified: true, Atoms: []string{atom}, AvailableAt: 1}
}

func groupsOf(facts []structuralconfluence.Fact) int { return len(structuralconfluence.Groups(facts)) }

// A structure of a shorter frame and a same-kind, same-side, overlapping structure of a longer frame are ONE source; two kinds stay independent.
func TestNestAcrossFramesMakesTheSameKindOnTwoFramesOneSource(t *testing.T) {
	for _, side := range []string{structuralconfluence.Buy, structuralconfluence.Sell} {
		frames := map[string]market.Timeframe{"m5": market.M5, "h1": market.H1, "ob": market.M15}
		m5 := fact("m5", "fvg", side, 4000, 4010, "gap:m5")
		h1 := fact("h1", "fvg", side, 4005, 4030, "gap:h1")
		ob := fact("ob", "order_block", side, 4004, 4012, "leg:ob")
		if got := groupsOf([]structuralconfluence.Fact{m5, h1}); got != 2 {
			t.Fatalf("%s: without the rule two frames count as two sources, got %d", side, got)
		}
		nested := nestAcrossFrames([]structuralconfluence.Fact{m5, h1}, frames)
		if got := groupsOf(nested); got != 1 {
			t.Fatalf("%s: the same kind overlapping across frames is one source, got %d groups", side, got)
		}
		mixed := nestAcrossFrames([]structuralconfluence.Fact{m5, h1, ob}, frames)
		if got := groupsOf(mixed); got != 2 {
			t.Fatalf("%s: a gap and an order block stay independent (gap nest + order block), got %d groups", side, got)
		}
		if len(mixed) != 3 || mixed[0].Low != 4000 || mixed[1].High != 4030 {
			t.Fatalf("%s: no fact is dropped, moved or resized: %+v", side, mixed)
		}
		// the inputs are not mutated
		if len(m5.Atoms) != 1 || len(h1.Atoms) != 1 {
			t.Fatalf("%s: input atoms were mutated", side)
		}
	}
}

func TestNestAcrossFramesLeavesNonOverlappingAndOppositeSidesAlone(t *testing.T) {
	frames := map[string]market.Timeframe{"a": market.M5, "b": market.H1, "c": market.H1}
	a := fact("a", "fvg", "buy", 4000, 4010, "gap:a")
	far := fact("b", "fvg", "buy", 4020, 4030, "gap:b")  // same kind and side, no overlap
	opp := fact("c", "fvg", "sell", 4000, 4010, "gap:c") // same kind, other side
	if got := groupsOf(nestAcrossFrames([]structuralconfluence.Fact{a, far, opp}, frames)); got != 3 {
		t.Fatalf("no overlap and opposite sides must not merge, got %d groups", got)
	}
	// Same frame: unchanged (the rule is cross-frame only).
	same := map[string]market.Timeframe{"a": market.H1, "b": market.H1}
	x := fact("a", "fvg", "buy", 4000, 4010, "gap:a")
	y := fact("b", "fvg", "buy", 4005, 4030, "gap:b")
	if got := groupsOf(nestAcrossFrames([]structuralconfluence.Fact{x, y}, same)); got != 2 {
		t.Fatalf("two gaps of one frame stay independent (as on a single frame), got %d", got)
	}
}

func TestZoneFrameIsTheLowestSupportingFrame(t *testing.T) {
	p := &pooledFacts{frames: map[string]market.Timeframe{"a": market.H1, "b": market.M15, "c": market.M5}}
	for _, c := range []struct {
		ids  []string
		want market.Timeframe
	}{{[]string{"a", "b"}, market.M15}, {[]string{"a"}, market.H1}, {[]string{"c", "a", "b"}, market.M5}, {[]string{"unknown"}, ""}} {
		if got := p.zoneFrame(c.ids); got != c.want {
			t.Fatalf("%v: got %q want %q", c.ids, got, c.want)
		}
	}
}

// A longer frame's structure can only be used by a touch candle that opened after that frame's candle CLOSED: no look-ahead through the pooling.
func TestPooledFactsNeverUseAnUnclosedLongerFrameBar(t *testing.T) {
	const h1 = int64(3600)
	var m5 []market.Candle
	for i := 0; i < 36; i++ { // three hours of M5 from t=0
		m5 = append(m5, market.Candle{Time: int64(i) * 300})
	}
	var h1Bars []market.Candle
	for i := 0; i < 3; i++ {
		h1Bars = append(h1Bars, market.Candle{Time: int64(i) * h1})
	}
	seen := []int{}
	h1Source := frameSource{tf: market.H1, period: h1, bars: h1Bars, at: func(count int) []structuralconfluence.Fact {
		seen = append(seen, count)
		return nil
	}}
	m5Source := frameSource{tf: market.M5, period: 300, bars: m5, at: func(int) []structuralconfluence.Fact { return nil }}
	p := newPooledFacts(m5, []frameSource{h1Source, m5Source})
	for _, c := range []struct{ asOf, want int }{{0, 0}, {11, 0}, {12, 1}, {23, 1}, {24, 2}, {36, 3}} {
		seen = nil
		p.at(c.asOf)
		if len(seen) != 1 || seen[0] != c.want {
			t.Fatalf("M5 index %d: H1 bars closed %v, want %d", c.asOf, seen, c.want)
		}
	}
}

// With [M5] alone the pooled facts are exactly the M5 frame's own at the M5 index (v4).
func TestPooledFactsOfM5AloneAreTheFramesOwn(t *testing.T) {
	var m5 []market.Candle
	for i := 0; i < 5; i++ {
		m5 = append(m5, market.Candle{Time: int64(i) * 300})
	}
	want := fact("a", "fvg", "buy", 1, 2, "gap:a")
	var asked []int
	src := frameSource{tf: market.M5, period: 300, bars: m5, at: func(count int) []structuralconfluence.Fact {
		asked = append(asked, count)
		return []structuralconfluence.Fact{want}
	}}
	p := newPooledFacts(m5, []frameSource{src})
	got := p.at(3)
	if len(got) != 1 || got[0].ID != "a" || len(got[0].Atoms) != 1 || asked[0] != 3 {
		t.Fatalf("got %+v asked %v", got, asked)
	}
	if p.frames["a"] != market.M5 {
		t.Fatalf("frame of the fact: %q", p.frames["a"])
	}
}

// A structure of a longer frame is support only if it covers the entry band's proximal edge; M5 structures always are (v4). BUY and SELL mirror.
func TestSupportOfEntryDropsHigherFrameStructuresThatMissTheProximalEdge(t *testing.T) {
	higher := func(id string) bool { return id == "h1-far" || id == "h1-covers" }
	for _, sell := range []bool{false, true} {
		v := &view{sell: sell}
		// BUY: region 100-110, proximal edge 110. The far H1 zone spans 80-101 (grazes the low tail), the covering one 95-120.
		mk := func(id string, low, high float64) structuralconfluence.Fact {
			f := fact(id, "supply_demand", "buy", low, high, "a:"+id)
			if sell {
				f.Low, f.High = -high, -low
			}
			return f
		}
		facts := []structuralconfluence.Fact{mk("m5", 100, 109), mk("h1-far", 80, 101), mk("h1-covers", 95, 120)}
		got := v.supportOfEntry(facts, 110, higher) // the proximal edge is in view coordinates (a BUY orientation) for both sides
		ids := map[string]bool{}
		for _, f := range got {
			ids[f.ID] = true
		}
		if !ids["m5"] || ids["h1-far"] || !ids["h1-covers"] {
			t.Fatalf("sell=%v: support %v", sell, ids)
		}
		if all := v.supportOfEntry(facts, 110, nil); len(all) != 3 {
			t.Fatalf("sell=%v: without frames every fact is support (v4), got %d", sell, len(all))
		}
	}
}
