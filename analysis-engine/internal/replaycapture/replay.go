package replaycapture

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/engine"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/marketdata"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/keylevel"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/transport/kafka"
)

// Result is everything one replay observed, in dispatch order.
type Result struct {
	Symbol     market.Symbol
	Primary    market.Timeframe
	Events     int
	Timeframes int
	// DerivedH4 is true when H4 was built from H1 rather than captured.
	DerivedH4 bool
	Options   EnvelopeOptions
	// Discovered lists each opportunity once, at the closed bar that first
	// showed it, in dispatch order.
	Discovered []opportunity.Candidate
}

// Options tunes a replay without changing what the engine sees by default.
type Options struct {
	// DeriveH4 builds H4 from H1 (UTC-aligned) when the capture has none. Off by
	// default because the production feed delivers no H4 at all
	// (config/instruments.yml: the live trendbar subscription supports only
	// M1/M5/M15/M30/H1), so the faithful replay has H1 as its only higher
	// timeframe. Turn it on only to explore what H4 would add.
	DeriveH4 bool
	// OnEvaluation observes each closed bar's strategy candidates (see
	// engine.Settings.OnEvaluation). Nil by default.
	OnEvaluation func(engine.Evaluation)
	// DisabledStrategies switches the named strategies off for this replay only
	// (the configuration is not touched). Independence tests use it to prove a
	// strategy's candidates do not depend on another strategy being enabled.
	DisabledStrategies []string
	// StrategyParameters overrides single parameters of the named strategies for
	// this replay only (the configuration is not touched). Sensitivity analyses use
	// it to show how a result moves when a coefficient does.
	StrategyParameters map[string]map[string]any
	// WithoutStopBudget replays the legacy-family strategies without the instrument stop budget (engine.WithoutLegacyStopBudget). Parity proofs against
	// the frozen Python publisher, which had no budget, set it.
	WithoutStopBudget bool
	// WithoutKeyLevelSweep replays Key Level without the instrument's require_reaction_sweep rule (engine.WithoutKeyLevelSweepRequirement). Every
	// WithoutStopBudget replay implies it: the frozen Python publisher had neither the stop budget nor the sweep rule. The measurement test sets it on
	// its own to see the budgeted engine with and without the rule.
	WithoutKeyLevelSweep bool
	// FrozenWindows replays with the candle windows of the frozen Python analysis (engine.WithFrozenWindows): session levels from the detection window and
	// no structure older than the M5 execution window. Every WithoutStopBudget replay implies it. FrozenSessionWindows and FrozenBinding each switch one
	// half on, for the measurement of what each does.
	FrozenWindows, FrozenSessionWindows, FrozenBinding bool
	// Telemetry, when set, is the recorder the replayed engine counts into (strategy refusals by reason, structure retirements, ...); read it with Snapshot after Replay.
	// Nil keeps a private recorder, as before.
	Telemetry *telemetry.Recorder
	// OnWithdrawn receives every live zone opportunity the engine withdrew because its structure was closed through (engine.Settings.OnWithdrawn).
	OnWithdrawn func(candidate opportunity.Candidate, at int64)
	// AfterEvent is called once each bar has been dispatched, with the bar's close time. cmd/replay -refusals-out reads the recorder here, so a
	// strategy's refusals can be dated (PR-PAR1).
	AfterEvent func(closedAt int64)
	// OnDiscovered is called with each opportunity at the closed bar that first showed it, with the engine's snapshot of that moment (PR-PAR1b: cmd/replay -capture
	// -setup-png-dir renders the setup from it). The snapshot is shared, not copied: keep it only for the opportunities you need.
	OnDiscovered func(candidate opportunity.Candidate, snapshot engine.AnalysisSnapshot)
	// LegacyWindowBars overrides the detector frames' window per timeframe for this replay only (the configuration is not touched). The ageing study of
	// docs/strategies/htf-zone-structure.md uses it to see which higher-timeframe zones the production window drops while they are still live.
	LegacyWindowBars map[market.Timeframe]int
	// RefuseWideStops puts back the stop envelope a standard XAU structure was held to before PR-SL60 (detectors refuse a structural stop wider than the instrument cap and
	// cut a wide band to fit it; RefuseWideDeepEntryMinimumWidthPips is the narrowest band they may cut to, 0 = the configured one). It is the configuration's rollback
	// (stop_envelope.refuse_wide: true) as an option, for the tests and studies that pin the detectors under that cap; an instrument that already refuses wide stops is unchanged.
	RefuseWideStops                     bool
	RefuseWideDeepEntryMinimumWidthPips float64
	// KeyLevelSource replaces the levels the Key Level strategy reads for this replay only (the frame, and every other strategy, keep theirs). It is a test
	// option like WithoutStopBudget with no production caller (test/architecture enforces that): docs/strategies/keylevel-edge-source.md measures whether
	// Key Level's edge is in the level or in the reaction with it.
	KeyLevelSource keylevel.LevelSource
}

// Replay dispatches a capture through the exact engine path a live feed uses
// and returns every opportunity it discovered. Two calls on the same inputs
// return identical results (no clock, no randomness, ordered iteration).
func Replay(doc *config.Document, capture *Capture, primary market.Timeframe, opts Options) (*Result, error) {
	settings, err := engine.LoadSettings(doc, primary, false)
	if err != nil {
		return nil, fmt.Errorf("loading Analysis Engine V2 settings: %w", err)
	}
	if err := engine.ApplyInstrument(&settings, doc, string(capture.Symbol)); err != nil {
		return nil, err
	}
	if opts.RefuseWideStops {
		engine.WithRefusedWideStops(&settings, opts.RefuseWideDeepEntryMinimumWidthPips)
	}
	if len(opts.LegacyWindowBars) > 0 {
		windows := make(map[market.Timeframe]int, len(settings.LegacyRead.WindowBars))
		for tf, n := range settings.LegacyRead.WindowBars {
			windows[tf] = n
		}
		for tf, n := range opts.LegacyWindowBars {
			windows[tf] = n
		}
		settings.LegacyRead.WindowBars = windows
	}
	if opts.WithoutStopBudget {
		engine.WithoutLegacyStopBudget(&settings)
	}
	if opts.WithoutStopBudget || opts.WithoutKeyLevelSweep {
		engine.WithoutKeyLevelSweepRequirement(&settings)
	}
	if opts.WithoutStopBudget || opts.FrozenWindows || opts.FrozenSessionWindows {
		engine.WithFrozenSessionWindows(&settings)
	}
	if opts.WithoutStopBudget || opts.FrozenWindows || opts.FrozenBinding {
		engine.WithFrozenBinding(&settings)
	}
	settings.OnEvaluation = opts.OnEvaluation
	settings.KeyLevelSource = opts.KeyLevelSource
	settings.OnWithdrawn = opts.OnWithdrawn
	for _, id := range opts.DisabledStrategies {
		found := false
		for i := range settings.Strategies {
			if string(settings.Strategies[i].ID) == id {
				settings.Strategies[i].Enabled = false
				found = true
			}
		}
		if !found {
			return nil, fmt.Errorf("disabled strategy %q is not configured", id)
		}
	}
	for id, overrides := range opts.StrategyParameters {
		found := false
		for i := range settings.Strategies {
			if string(settings.Strategies[i].ID) != id {
				continue
			}
			found = true
			params := make(map[string]any, len(settings.Strategies[i].Parameters)+len(overrides))
			for k, v := range settings.Strategies[i].Parameters {
				params[k] = v
			}
			for k, v := range overrides {
				params[k] = v
			}
			settings.Strategies[i].Parameters = params
		}
		if !found {
			return nil, fmt.Errorf("strategy %q is not configured", id)
		}
	}
	byTF := make(map[market.Timeframe][]market.Candle)
	for name := range capture.Timeframes {
		tf := market.Timeframe(name)
		candles, err := capture.Candles(tf)
		if err != nil {
			return nil, err
		}
		byTF[tf] = candles
	}
	derivedH4 := false
	if _, ok := byTF[market.H4]; opts.DeriveH4 && !ok && len(byTF[market.H1]) > 0 {
		byTF[market.H4] = DeriveH4(byTF[market.H1])
		derivedH4 = true
	}
	if len(byTF[primary]) == 0 {
		return nil, fmt.Errorf("capture has no %s bars", primary)
	}
	events, err := Events(capture.Symbol, byTF, marketdata.EventOriginReplay)
	if err != nil {
		return nil, err
	}
	raw, err := json.Marshal(doc.Raw())
	if err != nil {
		return nil, fmt.Errorf("fingerprinting config: %w", err)
	}
	sum := sha256.Sum256(raw)
	result := &Result{
		Symbol: capture.Symbol, Primary: primary, Events: len(events), Timeframes: len(byTF), DerivedH4: derivedH4,
		Options: EnvelopeOptions{
			Algorithm:         kafka.AlgorithmVersion{Structure: settings.Structure.Version, Liquidity: settings.Liquidity.Version},
			ConfigVersion:     3,
			ConfigFingerprint: hex.EncodeToString(sum[:]),
		},
	}
	e := engine.NewEngine(opts.Telemetry)
	if err := e.Register(capture.Symbol, settings); err != nil {
		return nil, fmt.Errorf("registering %s: %w", capture.Symbol, err)
	}
	seen := make(map[string]struct{})
	for _, event := range events {
		snap, err := e.Dispatch(event)
		if err != nil {
			return nil, fmt.Errorf("dispatching %s bar at t=%d: %w", event.Timeframe, event.Candle.Time, err)
		}
		for _, candidate := range snap.Opportunities {
			if _, exists := seen[candidate.ID]; exists {
				continue
			}
			seen[candidate.ID] = struct{}{}
			result.Discovered = append(result.Discovered, candidate)
			if opts.OnDiscovered != nil {
				opts.OnDiscovered(candidate, snap)
			}
		}
		if opts.AfterEvent != nil {
			minutes, _ := event.Timeframe.Minutes()
			opts.AfterEvent(event.Candle.Time + int64(minutes)*60)
		}
	}
	return result, nil
}
