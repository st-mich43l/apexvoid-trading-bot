// Package supply is the supply zone strategy (SELL only). It owns its whole mechanism: what a supply zone is and when it is dead (structure.go), how a reaction
// off it is confirmed (confirm.go), whether the entry is valid and the qualification (decision.go), the room in front of it (geometry.go) and the candidate it
// publishes (candidate.go). It reads the
// market only through the closed bars and facts of the frames in the context.
package supply

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sort"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

const ID strategy.StrategyID = "supply"
const Version = "v17"

const (
	structureVersion = "v2"
	liquidityVersion = "v1"
	zoneVersionUsed  = "v1"
	configVersion    = 3
)

// Strategy is the supply zone strategy.
type Strategy struct {
	strategyutil.RefusalCounter
	zones       strategyutil.ZoneLedger
	cfg         Config
	fingerprint string

	mu       sync.Mutex
	refusals map[strategy.Refusal]int64
}

func New(cfg strategy.Config) (strategy.Strategy, error) {
	if cfg.ID != ID {
		return nil, fmt.Errorf("supply: New called with strategy ID %q, want %q", cfg.ID, ID)
	}
	parsed, err := parseConfig(cfg.Parameters)
	if err != nil {
		return nil, fmt.Errorf("supply: %w", err)
	}
	s := &Strategy{cfg: parsed, fingerprint: configFingerprint(cfg)}
	s.cfg.StopBudget.Refusals = &s.RefusalCounter
	return s, nil
}

func (s *Strategy) ID() strategy.StrategyID { return ID }

// RequiredTimeframes is M5 alone: the registry evaluates a strategy when one of its required frames closes, and a decision is made on a closed M5 bar. The
// structure frames are read from the context when they exist.
func (s *Strategy) RequiredTimeframes() []market.Timeframe { return []market.Timeframe{market.M5} }

// Evaluate returns the confirmed reaction off the best zone of the structure frames (M15 and H1 by default). M5 confirms and executes; it never defines a
// zone.
func (s *Strategy) Evaluate(ctx *context.MarketContext) []opportunity.Candidate {
	base, ok := newView(ctx, &s.cfg)
	if !ok {
		return nil
	}
	refusals := map[strategy.Refusal]int64{}
	defer s.addRefusals(refusals)
	verdict := s.zones.Begin()
	defer verdict.Publish()
	var instances []instance
	var higher []band // this strategy's own zones on the frames processed so far (the longer periods first)
	for _, tf := range s.frameOrder() {
		frameContext := ctx.Timeframes[tf]
		if frameContext == nil || frameContext.Legacy == nil {
			continue
		}
		found, held := s.structureInstances(frameContext.Legacy, tf, base.frame.Bars, higher, verdict)
		higher = append(higher, held...)
		instances = append(instances, bind(tf, frameContext.Legacy.Bars, base.frame.Bars, found, s.cfg.BindWithinExecutionWindow)...)
	}
	decide := s.best
	if s.cfg.PublishOn == publishOnTap {
		decide = s.bestTap
	}
	d := decide(base, instances, func(in instance, reason string) {
		refusals[strategy.Refusal{Reason: reason, Timeframe: in.Timeframe}]++
	})
	if d == nil {
		return nil
	}
	candidate, ok := s.candidate(candidateContext{symbol: ctx.Symbol, market: ctx}, d)
	if !ok {
		return nil
	}
	return []opportunity.Candidate{candidate}
}

// frameOrder is the structure frames, the longest period first: a zone is scored against this strategy's zones on the frames above it.
func (s *Strategy) frameOrder() []market.Timeframe {
	order := append([]market.Timeframe(nil), s.cfg.StructureTimeframes...)
	sort.SliceStable(order, func(i, j int) bool {
		a, _ := order[i].Minutes()
		b, _ := order[j].Minutes()
		return a > b
	})
	return order
}

func (s *Strategy) addRefusals(found map[strategy.Refusal]int64) {
	if len(found) == 0 {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.refusals == nil {
		s.refusals = map[strategy.Refusal]int64{}
	}
	for k, n := range found {
		s.refusals[k] += n
	}
}

// TakeZoneLiveness reports which supply zones the last evaluation still held and which it judged finished (strategy.ZoneReporter).
func (s *Strategy) TakeZoneLiveness() (opportunity.ZoneLiveness, bool) { return s.zones.Take() }

// TakeRefusals returns the refusals counted since the last call and resets them (strategy.RefusalReporter).
func (s *Strategy) TakeRefusals() map[strategy.Refusal]int64 {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := s.refusals
	s.refusals = nil
	return out
}

// configFingerprint is the strategy's version-pinned parameter digest.
func configFingerprint(cfg strategy.Config) string {
	keys := make([]string, 0, len(cfg.Parameters))
	for k := range cfg.Parameters {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	canonical := string(cfg.ID) + "\x00" + cfg.Version
	for _, k := range keys {
		canonical += "\x00" + k + "=" + fmt.Sprint(cfg.Parameters[k])
	}
	sum := sha256.Sum256([]byte(canonical))
	return hex.EncodeToString(sum[:16])
}
