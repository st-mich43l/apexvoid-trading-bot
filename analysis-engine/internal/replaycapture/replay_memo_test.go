package replaycapture_test

// One real replay per distinct (configuration, capture, options) in the whole test binary. Most replay tests ask the same question of the same real bars (the default
// parameters over a production fixture); a replay costs seconds, so the tests share the answer instead of recomputing it. Tests that mutate a capture (a mirror, a cut
// history, a replaced bar) still run their own replay, because their bars hash differently. Concurrent identical requests wait for the first one.

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"sort"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/replaycapture"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
)

type memoEntry struct {
	once   sync.Once
	result *replaycapture.Result
	rec    *telemetry.Recorder
	err    error
}

var (
	memoMu      sync.Mutex
	memoEntries = map[string]*memoEntry{}
)

// memoKey identifies a replay by what it reads: the configuration, every bar of the capture, the primary frame and the options that change the result.
func memoKey(doc *config.Document, capture *replaycapture.Capture, primary market.Timeframe, opts replaycapture.Options) (string, error) {
	h := sha256.New()
	enc := json.NewEncoder(h)
	disabled := append([]string(nil), opts.DisabledStrategies...)
	sort.Strings(disabled)
	if err := enc.Encode([]any{doc.Raw(), capture.Symbol, capture.Timeframes, string(primary), disabled, opts.StrategyParameters, opts.LegacyWindowBars,
		opts.DeriveH4, opts.WithoutStopBudget, opts.WithoutKeyLevelSweep, opts.FrozenWindows, opts.FrozenSessionWindows, opts.FrozenBinding}); err != nil {
		return "", err
	}
	return fmt.Sprintf("%x", h.Sum(nil)), nil
}

// memoReplay is replaycapture.Replay with the answer shared between identical requests. A request with a hook or a key-level source observes the run itself, so it is
// never shared. The result is read-only; the caller's Telemetry recorder receives the replay's counters.
func memoReplay(doc *config.Document, capture *replaycapture.Capture, primary market.Timeframe, opts replaycapture.Options) (*replaycapture.Result, error) {
	if opts.OnEvaluation != nil || opts.OnWithdrawn != nil || opts.KeyLevelSource != nil {
		return replaycapture.Replay(doc, capture, primary, opts)
	}
	key, err := memoKey(doc, capture, primary, opts)
	if err != nil {
		return nil, err
	}
	memoMu.Lock()
	e := memoEntries[key]
	if e == nil {
		e = &memoEntry{}
		memoEntries[key] = e
	}
	memoMu.Unlock()
	e.once.Do(func() {
		run := opts
		e.rec = telemetry.NewRecorder()
		run.Telemetry = e.rec
		e.result, e.err = replaycapture.Replay(doc, capture, primary, run)
	})
	if e.err != nil {
		return nil, e.err
	}
	if opts.Telemetry != nil {
		opts.Telemetry.Merge(e.rec)
	}
	return e.result, nil
}
