package confluencezone

import (
	"sort"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structuralconfluence"
)

// frameSource is one structure frame's facts: the structures the zone chain finds on that frame's own closed bars, as they stood after `count` of those bars.
type frameSource struct {
	tf     market.Timeframe
	period int64
	bars   []market.Candle
	at     func(count int) []structuralconfluence.Fact
}

// newFrameSource reads one frame's structures as facts, each judged on that frame's own bars. ok is false when the frame is not readable.
func newFrameSource(d *strategyutil.LegacyDetector, tf market.Timeframe) (frameSource, bool) {
	minutes, known := tf.Minutes()
	if !known || d == nil {
		return frameSource{}, false
	}
	period := int64(minutes) * 60
	frame := d.Frame
	chain := structuralconfluence.Frame{Bars: frame.Bars, Legs: frame.Legs, Breaks: frame.Breaks, Swings: frame.Swings, PeriodSeconds: period}
	src := frameSource{tf: tf, period: period, bars: frame.Bars}
	switch {
	case frame.StructuralInstancesAsOf != nil:
		cache := map[int][]structuralconfluence.Fact{}
		src.at = func(count int) []structuralconfluence.Fact {
			if got, ok := cache[count]; ok {
				return got
			}
			got := structuralconfluence.DeriveFacts(chain, frame.StructuralInstancesAsOf(count))
			cache[count] = got
			return got
		}
	case frame.Techniques != nil:
		present := structuralconfluence.DeriveFacts(chain, frame.Techniques())
		src.at = func(int) []structuralconfluence.Fact { return present }
	default:
		return frameSource{}, false
	}
	return src, true
}

// closedBefore is how many of the frame's bars had closed by `limit` (Unix seconds): the structures a candle opening at `limit` could rely on.
func (f frameSource) closedBefore(limit int64) int {
	return sort.Search(len(f.bars), func(i int) bool { return f.bars[i].Time+f.period > limit })
}

// pooledFacts is the facts of every structure frame as they stood before the M5 candle at `asOf` opened (asOf == len(m5) is now). The M5 frame's own facts are taken
// at the M5 index itself, so [M5] alone is exactly v4. Facts are listed lowest frame first and deduplicated by ID, so a structure found on two frames keeps the
// lower one; frames records the frame each fact was first seen on.
type pooledFacts struct {
	m5      []market.Candle
	sources []frameSource // ascending frame length
	frames  map[string]market.Timeframe
	cache   map[int][]structuralconfluence.Fact
}

func newPooledFacts(m5 []market.Candle, sources []frameSource) *pooledFacts {
	sort.SliceStable(sources, func(i, j int) bool { return sources[i].period < sources[j].period })
	return &pooledFacts{m5: m5, sources: sources, frames: map[string]market.Timeframe{}, cache: map[int][]structuralconfluence.Fact{}}
}

func (p *pooledFacts) at(asOf int) []structuralconfluence.Fact {
	if got, ok := p.cache[asOf]; ok {
		return got
	}
	limit := int64(0)
	switch {
	case len(p.m5) == 0:
	case asOf < len(p.m5):
		limit = p.m5[asOf].Time
	default:
		limit = p.m5[len(p.m5)-1].Time + periodSeconds
	}
	var pooled []structuralconfluence.Fact
	seen := map[string]bool{}
	for _, src := range p.sources {
		count := asOf
		if src.tf != market.M5 {
			count = src.closedBefore(limit)
		}
		for _, f := range src.at(count) {
			if seen[f.ID] {
				continue
			}
			seen[f.ID] = true
			if _, ok := p.frames[f.ID]; !ok {
				p.frames[f.ID] = src.tf
			}
			pooled = append(pooled, f)
		}
	}
	pooled = nestAcrossFrames(pooled, p.frames)
	p.cache[asOf] = pooled
	return pooled
}

// nestAcrossFrames makes a structure of a shorter frame and a structure of the same kind and side on a longer frame that overlaps it ONE source: the lower one is the
// same thesis seen on a finer frame, not a second independent fact. It only adds a shared provenance atom; no fact is dropped, moved or resized, and two structures of
// different kinds (a gap inside an order block) stay independent, exactly as on a single frame.
func nestAcrossFrames(facts []structuralconfluence.Fact, frames map[string]market.Timeframe) []structuralconfluence.Fact {
	rank := func(id string) int {
		minutes, _ := frames[id].Minutes()
		return minutes
	}
	out := append([]structuralconfluence.Fact(nil), facts...)
	for i := range out {
		for j := range out {
			if rank(out[i].ID) >= rank(out[j].ID) || out[i].Source != out[j].Source || out[i].Side != out[j].Side {
				continue
			}
			if _, _, width := structuralconfluence.Overlap(out[i].Low, out[i].High, out[j].Low, out[j].High); !(width > 0) {
				continue
			}
			atom := "frame-nest:" + out[j].ID
			out[i].Atoms = append(append([]string(nil), out[i].Atoms...), atom)
			if !hasAtom(out[j].Atoms, atom) {
				out[j].Atoms = append(append([]string(nil), out[j].Atoms...), atom)
			}
		}
	}
	return out
}

func hasAtom(atoms []string, want string) bool {
	for _, a := range atoms {
		if a == want {
			return true
		}
	}
	return false
}

// zoneFrame is the lowest frame among a region's supporting structures: the frame the zone lives on, and the one a close withdraws it on.
func (p *pooledFacts) zoneFrame(support []string) market.Timeframe {
	lowest := market.Timeframe("")
	lowestMinutes := 0
	for _, id := range support {
		tf, ok := p.frames[id]
		if !ok {
			continue
		}
		minutes, _ := tf.Minutes()
		if lowest == "" || minutes < lowestMinutes {
			lowest, lowestMinutes = tf, minutes
		}
	}
	return lowest
}

// frameSources reads the configured structure frames from the context.
func (s *Strategy) frameSources(ctx *analysiscontext.MarketContext, m5 *strategyutil.LegacyDetector) []frameSource {
	var sources []frameSource
	for _, tf := range s.cfg.StructureTimeframes {
		d := m5
		if tf != market.M5 {
			var ok bool
			if d, ok = strategyutil.NewLegacyDetectorForFrame(ctx, tf, s.legacy); !ok {
				continue
			}
		}
		if src, ok := newFrameSource(d, tf); ok {
			sources = append(sources, src)
		}
	}
	return sources
}

// higherFrame reports whether the structure was found on a frame above M5.
func (p *pooledFacts) higherFrame(id string) bool {
	tf, ok := p.frames[id]
	return ok && tf != market.M5
}
