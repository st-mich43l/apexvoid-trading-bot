package engine

import (
	"sort"
	"sync"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/candle"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/arbitration"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/fib"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/indicator"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/keylevel"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/legacyread"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/liquidity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/mad"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/marketdata"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/momentum"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/session"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/state"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	strategykeylevel "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/keylevel"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/structure"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/telemetry"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/transport/kafka"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/trendline"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/zone"
)

// SymbolWorker owns one symbol's mutable SymbolState and every update to
// it — source task §30/§41: "one symbol worker owns that symbol's
// mutable state... FIFO per symbol." Apply's own mutex is what provides
// that FIFO guarantee: two goroutines calling Apply for the SAME symbol
// serialize; different symbols' SymbolWorkers never share a lock, so they
// process concurrently (proven under `go test -race ./...`, not just
// documented — see test/engine/worker_test.go).
type SymbolWorker struct {
	mu        sync.Mutex
	state     *state.SymbolState
	settings  Settings
	telemetry *telemetry.Recorder
	registry  *strategy.Registry
	publisher *OpportunityPublisher // nil = no Kafka opportunity publication
	algo      kafka.AlgorithmVersion
	// lastArbitration is the previous Arbitrate() result for this symbol,
	// keyed by opportunity ID - Phase 2's diff base so only a changed
	// decision is republished (see arbitrate's own doc comment).
	lastArbitration map[string]arbitration.Decision

	// swingStages is the HTF swing plan's stage of every live and recently ended point of interest as of its last evaluation (swingStagesKnown false until it
	// evaluated once). It is published beside the live set so the Algo Bot can tell the owner about a plan that is armed or waiting, which is not yet an opportunity.
	swingStages      []opportunity.SwingContext
	swingEvents      []opportunity.SwingEvent
	swingStagesKnown bool

	// legacyFrames caches each timeframe's detector-contract read by its
	// latest closed bar.
	// health counts a short or holed candle history (history_health.go).
	health historyHealth

	legacyFrames map[market.Timeframe]legacyFrameCache
	legacyWeekly legacyWeeklyCache

	// techniqueZoneAt/state cache the parity-tested technique population by
	// its latest primary closed bar. Other timeframe events reuse it.
	techniqueZoneAt    int64
	techniqueZoneValid bool
	techniqueZoneState zone.ZoneState
}

// NewSymbolWorker returns a worker for symbol with an empty SymbolState
// bounded per settings.HistoryDepths. It also constructs this
// symbol's own strategy.Registry from settings.Strategies and this
// module's fixed strategyFactories composition root (strategies.go) —
// once, here, not on every Apply, since a Registry's constructed
// Strategy instances are immutable after New (no per-symbol mutable
// state lives on them; see e.g. supply.Strategy's own fields), so
// re-evaluating the same Registry concurrently across events for THIS
// symbol is safe under Apply's own mutex, and a distinct Registry per
// worker keeps a future per-symbol config override (not implemented
// today, see Engine.Register's doc comment) trivial to support without
// restructuring this constructor.
func NewSymbolWorker(symbol market.Symbol, settings Settings, recorder *telemetry.Recorder, publisher *OpportunityPublisher) (*SymbolWorker, error) {
	ws, err := state.NewSymbolState(symbol, settings.HistoryDepths, settings.AllowReplaceForming)
	if err != nil {
		return nil, err
	}
	factories := strategyFactories
	if settings.KeyLevelSource != nil {
		factories = make(map[strategy.StrategyID]strategy.Factory, len(strategyFactories))
		for id, factory := range strategyFactories {
			factories[id] = factory
		}
		factories[strategykeylevel.ID] = func(cfg strategy.Config) (strategy.Strategy, error) {
			built, err := strategykeylevel.New(cfg)
			if err != nil {
				return nil, err
			}
			built.(*strategykeylevel.Strategy).UseLevelSource(settings.KeyLevelSource)
			return built, nil
		}
	}
	registry, err := strategy.NewRegistry(settings.Strategies, factories)
	if err != nil {
		return nil, err
	}
	if recorder == nil {
		recorder = telemetry.NewRecorder()
	}
	algo := kafka.AlgorithmVersion{Structure: settings.Structure.Version, Liquidity: settings.Liquidity.Version}
	return &SymbolWorker{
		state: ws, settings: settings, telemetry: recorder, registry: registry, publisher: publisher, algo: algo,
		lastArbitration: make(map[string]arbitration.Decision),
	}, nil
}

// ApplyWithResult is Apply with the MarketHistory append disposition made
// explicit for a transport runtime. Domain sequencing remains owned by
// marketdata; callers only observe the result for telemetry and cursor
// decisions.
func (w *SymbolWorker) ApplyWithResult(event marketdata.BarEvent) (AnalysisSnapshot, marketdata.AppendResult, error) {
	w.mu.Lock()
	defer w.mu.Unlock()

	symbolLabel := string(w.state.Symbol)
	tfLabel := string(event.Timeframe)
	done := w.telemetry.Time(telemetry.PhaseEventTotal, symbolLabel, tfLabel)
	defer done()

	doneMD := w.telemetry.Time(telemetry.PhaseMarketData, symbolLabel, tfLabel)
	result, err := w.state.History.Append(event)
	doneMD()

	switch {
	case err != nil:
		w.telemetry.Count(telemetry.CounterEventsRejected, symbolLabel, tfLabel, 1)
		return AnalysisSnapshot{}, result, err
	case result == marketdata.AppendDuplicate:
		w.telemetry.Count(telemetry.CounterDuplicateEvents, symbolLabel, tfLabel, 1)
		return SnapshotFrom(w.state, w.settings, event.Candle.Time), result, nil
	case result == marketdata.AppendOutOfOrder:
		w.telemetry.Count(telemetry.CounterOutOfOrderEvents, symbolLabel, tfLabel, 1)
		return SnapshotFrom(w.state, w.settings, event.Candle.Time), result, nil
	case result == marketdata.AppendConflict:
		// Correction policy: the
		// original, already-analyzed candle is kept — structure/liquidity
		// already computed from it must never be silently retroactively
		// rewritten — and the conflict is counted under its own distinct
		// counter so an operator can see it happened, unlike an ordinary
		// duplicate which is expected and benign.
		w.telemetry.Count(telemetry.CounterConflictEvents, symbolLabel, tfLabel, 1)
		return SnapshotFrom(w.state, w.settings, event.Candle.Time), result, nil
	}
	w.telemetry.Count(telemetry.CounterEventsProcessed, symbolLabel, tfLabel, 1)
	if event.PublishesOpportunity() {
		w.publisher.ResumeLive(w.state.Symbol)
	}

	tfh := w.state.History.For(event.Timeframe)
	candles := tfh.Snapshot()
	w.health.observe(w, event.Timeframe, candleTimes(candles))

	doneInd := w.telemetry.Time(telemetry.PhaseIndicator, symbolLabel, tfLabel)
	atrSeries, err := indicator.CanonicalATR(candles, w.settings.ATR.Length, w.settings.ATR.Algorithm)
	doneInd()
	if err != nil {
		return AnalysisSnapshot{}, result, err
	}
	w.state.Measurements.SetATR(event.Timeframe, atrSeries)

	doneStruct := w.telemetry.Time(telemetry.PhaseStructure, symbolLabel, tfLabel)
	structState := structure.Update(candles, atrSeries, event.Timeframe, w.settings.Structure)
	doneStruct()
	w.state.Structure.Set(event.Timeframe, structState)

	doneZone := w.telemetry.Time(telemetry.PhaseZone, symbolLabel, tfLabel)
	zoneState := zone.Update(candles, atrSeries, structState.Swings, structState.Breaks, event.Timeframe, w.settings.Zone)
	doneZone()
	w.state.Zone.Set(event.Timeframe, zoneState)

	doneLiq := w.telemetry.Time(telemetry.PhaseLiquidity, symbolLabel, tfLabel)
	liqState := liquidity.Update(candles, atrSeries, structState.Swings, w.settings.Liquidity)
	doneLiq()
	w.state.Liquidity.Set(event.Timeframe, liqState)

	doneTrend := w.telemetry.Time(telemetry.PhaseTrendline, symbolLabel, tfLabel)
	trendState := trendline.Update(candles, atrSeries, structState.Swings, w.settings.Trendline)
	doneTrend()
	w.state.Trendline.Set(event.Timeframe, trendState)
	doneKeyLevel := w.telemetry.Time(telemetry.PhaseKeyLevel, symbolLabel, tfLabel)
	keyLevelState := keylevel.Update(candles, atrSeries, structState.Swings, w.settings.KeyLevel)
	doneKeyLevel()
	w.state.KeyLevel.Set(event.Timeframe, keyLevelState)
	doneSession := w.telemetry.Time(telemetry.PhaseSession, symbolLabel, tfLabel)
	sessionState := session.Update(candles, w.settings.Session)
	doneSession()
	w.state.Session.Set(event.Timeframe, sessionState)

	doneFib := w.telemetry.Time(telemetry.PhaseFib, symbolLabel, tfLabel)
	fibState := fib.Update(candles, structState.Swings, w.settings.Fib)
	doneFib()
	w.state.Fib.Set(event.Timeframe, fibState)

	doneCtx := w.telemetry.Time(telemetry.PhaseContext, symbolLabel, tfLabel)
	w.rebuildContext()
	doneCtx()

	// Run every enabled strategy that declared event.Timeframe
	// as a dependency against the just-rebuilt canonical context, then
	// feed whatever Candidates it returns through this symbol's own
	// Opportunity lifecycle. A Registry/Book error here is a real
	// correctness bug (a misbehaving strategy, a lifecycle contract
	// violation) — never a routine business outcome — so it aborts this
	// Apply the same way an indicator.CanonicalATR error already does
	// above, rather than silently swallowing it.
	doneStrat := w.telemetry.Time(telemetry.PhaseStrategy, symbolLabel, tfLabel)
	evaluation, evalErr := w.registry.Evaluate(&w.state.Context, event.Timeframe)
	doneStrat()
	if evalErr != nil {
		return AnalysisSnapshot{}, result, evalErr
	}
	for _, refused := range evaluation.StopBudgetRefused {
		w.telemetry.Count(telemetry.CounterStrategyStopBudgetRefused, symbolLabel, tfLabel, int64(refused))
	}
	for _, refused := range evaluation.UnsweptRefused {
		w.telemetry.Count(telemetry.CounterStrategyKeyLevelUnsweptRefused, symbolLabel, tfLabel, int64(refused))
	}
	// What a strategy that owns its mechanism refused, by its own reason (fvg v7).
	for id, taken := range evaluation.Refusals {
		for refusal, n := range taken {
			w.telemetry.CountStrategyRefusal(symbolLabel, string(id), string(refusal.Timeframe), refusal.Reason, n)
		}
	}
	// Features a strategy measured in its own evaluation (Key Level v13: kl_major_levels_in_book{source}, summed over evaluations).
	for id, taken := range evaluation.Features {
		for feature, n := range taken {
			w.telemetry.CountStrategyFeature(symbolLabel, string(id), string(feature.Timeframe), feature.Name, feature.Value, n)
		}
	}

	if evaluation.SwingStagesReported {
		w.swingStages, w.swingEvents, w.swingStagesKnown = evaluation.SwingStages, evaluation.SwingEvents, true
	}

	doneOpp := w.telemetry.Time(telemetry.PhaseOpportunity, symbolLabel, tfLabel)
	// Invalidation is evaluated before this bar's strategy observations so a
	// previously live setup cannot be re-observed after its own confirmed close
	// has already broken the technical threshold.  The Book matches the close
	// only to candidates observed on this timeframe; M1 cannot invalidate an
	// M5 thesis (or vice versa) by accident.
	for _, invalidated := range w.state.Opportunities.InvalidateByClose(
		event.Timeframe, event.Candle.Close, event.Candle.Time,
	) {
		w.observeTransition(invalidated, symbolLabel, tfLabel, event.PublishesOpportunity())
	}
	// A published zone whose structure was closed through by this bar (on the structure's own timeframe) is withdrawn on the spot, so a block that already
	// broke can never be filled later (docs/strategies/order-block-definition.md, rule C).
	for _, withdrawn := range w.state.Opportunities.InvalidateByStructureClose(
		event.Timeframe, event.Candle.Close, event.Candle.Time, w.structureBreakBuffer(event.Timeframe, atrSeries),
	) {
		w.telemetry.CountReason(telemetry.CounterOpportunityStructureClosedThrough, symbolLabel, string(withdrawn.Record.Candidate.Structure.Timeframe), string(withdrawn.Record.Candidate.Strategy), 1)
		if w.settings.OnWithdrawn != nil {
			w.settings.OnWithdrawn(withdrawn.Record.Candidate, event.Candle.Time)
		}
		w.observeTransition(withdrawn, symbolLabel, tfLabel, event.PublishesOpportunity())
	}
	// A zone's lifecycle governs the lifecycle of what rests on it: an opportunity whose zone its strategy has just judged finished (or no longer holds) ends
	// now, before this bar's observations, whether or not price ever reached its stop. A zone that is only remote or ineligible is live and untouched.
	for _, strategyID := range sortedZoneReporters(evaluation.Zones) {
		for _, retired := range w.state.Opportunities.RetireByZones(strategyID, evaluation.Zones[strategyID], event.Candle.Time) {
			frame := retired.Record.Candidate.StructureTimeframe
			if frame == "" {
				frame = retired.Record.Candidate.ObservedTimeframe
			}
			w.telemetry.CountReason(telemetry.CounterOpportunityZoneRetired, symbolLabel, string(frame), string(retired.Record.Terminal.Reason), 1)
			w.observeTransition(retired, symbolLabel, tfLabel, event.PublishesOpportunity())
		}
	}
	var enriched []opportunity.Candidate
	for i := range evaluation.Candidates {
		// Overwrite the strategy's own narrower per-strategy-parameters
		// placeholder (see e.g. supply.configFingerprint's doc comment)
		// with the real whole-resolved-document provenance — this is the
		// enrichment that concrete strategies require as
		// expected to perform, now that engine (which alone reaches
		// *config.Document) is the one applying it.
		evaluation.Candidates[i].Provenance.ConfigVersion = w.settings.ConfigVersion
		evaluation.Candidates[i].Provenance.ConfigFingerprint = w.settings.ConfigFingerprint
		candidate, timingErr := opportunity.AtFirstObservation(evaluation.Candidates[i], event.Candle.Time)
		if timingErr != nil {
			doneOpp()
			return AnalysisSnapshot{}, result, timingErr
		}
		candidate, timingErr = opportunity.NormalizeGeometry(candidate, w.settings.Geometry)
		if timingErr != nil {
			doneOpp()
			return AnalysisSnapshot{}, result, timingErr
		}
		if EntryZoneBelowMinimumWidth(candidate, w.settings.Geometry, w.settings.InstrumentEntryZoneMinimumWidthPips) {
			// A real zone too thin to be an entry zone is refused as it is: width is never manufactured and the structural invalidation never moved to make it.
			w.telemetry.CountStrategyRefusal(symbolLabel, string(candidate.Strategy), string(candidate.ObservedTimeframe), RefusedEntryZoneBelowMinimumWidth, 1)
			continue
		}
		if level, blocked := w.settings.BlockedByDefendedLevel(candidate); blocked {
			log.Info("opportunity not opened: buy into defended level", "symbol", w.state.Symbol, "strategy", candidate.Strategy, "defended_level", level, "entry_low", candidate.Entry.Low, "entry_high", candidate.Entry.High)
			continue
		}
		candidate.ObservedTimeframe = event.Timeframe
		candidate.Technical = w.technicalContext(event, candidate.Strategy, candidate.Direction, candidate.Entry.Low, candidate.Entry.High, candidate.FormedAt, candidate.Reaction)
		if candidate.Technical != nil {
			candidate.Technical.Confluence = w.confluenceContext(event, candidate, candidate.Technical)
			if candidate.DetectorConfluence != nil {
				candidate.Technical.Confluence = candidate.DetectorConfluence
			}
		}
		stopConfig := w.settings.StopEnvelope
		if w.settings.InstrumentStopEnvelopeConfigured {
			stopConfig.InstrumentMinPips = w.settings.InstrumentStopMinPips
			stopConfig.InstrumentMaxPips = w.settings.InstrumentStopMaxPips
			stopConfig.InstrumentConfigured = true
		}
		candidate.StopEnvelope = computeStopEnvelope(candidate, w.settings.Geometry, stopConfig)
		enriched = append(enriched, candidate)
		observed, obsErr := w.state.Opportunities.Observe(candidate, event.Candle.Time)
		if obsErr != nil {
			doneOpp()
			return AnalysisSnapshot{}, result, obsErr
		}
		if observed.Kind == opportunity.TransitionCreated {
			w.countFeatures(candidate, symbolLabel)
		}
		w.observeTransition(observed, symbolLabel, tfLabel, event.PublishesOpportunity())
	}
	for _, expired := range w.state.Opportunities.Expire(event.Candle.Time) {
		w.observeTransition(expired, symbolLabel, tfLabel, event.PublishesOpportunity())
	}
	doneOpp()
	if w.settings.OnEvaluation != nil && len(evaluation.Evaluated) > 0 {
		w.settings.OnEvaluation(Evaluation{Symbol: w.state.Symbol, Timeframe: event.Timeframe, BarTime: event.Candle.Time, Candidates: enriched, Context: &w.state.Context, SwingStages: evaluation.SwingStages})
	}

	doneArb := w.telemetry.Time(telemetry.PhaseArbitration, symbolLabel, tfLabel)
	w.arbitrate(event.Candle.Time, event.Candle.Close, event.PublishesOpportunity())
	doneArb()

	doneSnap := w.telemetry.Time(telemetry.PhaseSnapshot, symbolLabel, tfLabel)
	snap := SnapshotFrom(w.state, w.settings, event.Candle.Time)
	if w.swingStagesKnown {
		snap.SwingStages, snap.SwingStagesKnown = cloneSwingStages(w.swingStages), true
		snap.SwingEvents = append([]opportunity.SwingEvent(nil), w.swingEvents...)
	}
	doneSnap()
	return snap, result, nil
}

func cloneSwingStages(in []opportunity.SwingContext) []opportunity.SwingContext {
	out := make([]opportunity.SwingContext, len(in))
	for i := range in {
		out[i] = *in[i].Clone()
	}
	return out
}

// sortedZoneReporters is the strategies that reported a zone verdict, in a fixed order, so replays publish retirements in the same order.
func sortedZoneReporters(zones map[opportunity.StrategyID]opportunity.ZoneLiveness) []opportunity.StrategyID {
	ids := make([]opportunity.StrategyID, 0, len(zones))
	for id := range zones {
		ids = append(ids, id)
	}
	sort.Slice(ids, func(i, j int) bool { return ids[i] < ids[j] })
	return ids
}

// countFeatures counts, once per created opportunity, the measured features a strategy published as quality measures (fvg and order_block v9: prior_sweep
// 0/1 and break_kind bos/choch/none) under strategy_feature{strategy, feature, value, structure_timeframe}. A tally of what was published; it never blocks.
func (w *SymbolWorker) countFeatures(candidate opportunity.Candidate, symbol string) {
	structureTimeframe := string(candidate.StructureTimeframe)
	published := structureTimeframe
	if published == "" && candidate.Structure != nil {
		published = string(candidate.Structure.Timeframe)
	}
	if published == "" {
		published = string(candidate.ObservedTimeframe)
	}
	w.telemetry.CountStrategyPublished(symbol, string(candidate.Strategy), published, 1)
	if sweep, ok := candidate.Quality.Components["prior_sweep"]; ok {
		value := "0"
		if sweep >= 0.5 {
			value = "1"
		}
		w.telemetry.CountStrategyFeature(symbol, string(candidate.Strategy), structureTimeframe, "prior_sweep", value, 1)
	}
	// Key Level v14 (PR-KL15): swept or unswept reaction, published only under major_sweep_mode optional.
	if swept, ok := candidate.Quality.Components["kl_reaction_swept"]; ok {
		value := "unswept"
		if swept >= 0.5 {
			value = "swept"
		}
		w.telemetry.CountStrategyFeature(symbol, string(candidate.Strategy), structureTimeframe, "reaction_sweep", value, 1)
	}
	if kind, ok := candidate.Quality.Components["break_kind"]; ok {
		value := "none"
		switch {
		case kind > 0.5:
			value = "bos"
		case kind < -0.5:
			value = "choch"
		}
		w.telemetry.CountStrategyFeature(symbol, string(candidate.Strategy), structureTimeframe, "break_kind", value, 1)
	}
}

// observeTransition records one opportunity lifecycle transition under
// its own counter (TransitionNoop is deliberately uncounted — see
// telemetry.CounterOpportunitiesCreated's doc comment) and, for a
// publishable transition (source task §81: Created/Invalidated/Expired —
// Transition.ShouldPublish()), hands it to the shared OpportunityPublisher
// for background Kafka delivery. Enqueue is a fast, lock-only
// append — see OpportunityPublisher's own doc comment for why the actual
// network call never happens on this path — and is a no-op on a nil
// w.publisher (Kafka disabled/absent).
func (w *SymbolWorker) observeTransition(t opportunity.Transition, symbol, timeframe string, publish bool) {
	switch t.Kind {
	case opportunity.TransitionCreated:
		w.telemetry.Count(telemetry.CounterOpportunitiesCreated, symbol, timeframe, 1)
	case opportunity.TransitionActivated:
		w.telemetry.Count(telemetry.CounterOpportunitiesActivated, symbol, timeframe, 1)
	case opportunity.TransitionDuplicate:
		w.telemetry.Count(telemetry.CounterOpportunitiesDuplicate, symbol, timeframe, 1)
	case opportunity.TransitionInvalidated:
		w.telemetry.Count(telemetry.CounterOpportunitiesInvalidated, symbol, timeframe, 1)
	case opportunity.TransitionExpired:
		w.telemetry.Count(telemetry.CounterOpportunitiesExpired, symbol, timeframe, 1)
	}
	w.publisher.Observe(w.state.Symbol, w.algo, t, publish)
}

// Snapshot returns the current AnalysisSnapshot without applying a new
// event — also mutex-guarded, so it never observes a half-updated state
// mid-Apply.
func (w *SymbolWorker) Snapshot(now int64) AnalysisSnapshot {
	w.mu.Lock()
	defer w.mu.Unlock()
	return SnapshotFrom(w.state, w.settings, now)
}

func (w *SymbolWorker) rebuildContext() {
	perTF := make(map[market.Timeframe]context.TimeframeInput, len(w.state.History.Timeframes))
	for tf := range w.state.History.Timeframes {
		structState, sok := w.state.Structure.Get(tf)
		liqState, lok := w.state.Liquidity.Get(tf)
		if !sok || !lok {
			continue // no bar has closed for this timeframe yet
		}
		atrSeries := w.state.Measurements.ATR(tf)
		var lastATR float64
		if len(atrSeries) > 0 {
			lastATR = atrSeries[len(atrSeries)-1]
		}
		zoneState, _ := w.state.Zone.Get(tf)
		if tf == w.settings.PrimaryTimeframe {
			zoneState = w.techniqueZones(zoneState)
		}
		trendState, _ := w.state.Trendline.Get(tf)
		keyLevelState, _ := w.state.KeyLevel.Get(tf)
		sessionState, _ := w.state.Session.Get(tf)
		fibState, _ := w.state.Fib.Get(tf)
		perTF[tf] = context.TimeframeInput{
			Candles: w.state.History.For(tf).Snapshot(), Structure: structState, Liquidity: liqState, Zones: zoneState,
			Trendline: trendState, KeyLevel: keyLevelState, Session: sessionState, Fib: fibState, ATR: lastATR,
			ATRSeries: atrSeries, RegimeConfig: w.settings.Regime, MADConfig: w.settings.MAD, Geometry: w.settings.Geometry,
			Momentum: momentum.Classify(w.state.History.For(tf).Snapshot(), atrSeries, w.settings.Momentum),
		}
	}
	w.state.Context = context.Build(w.state.Symbol, w.settings.PrimaryTimeframe, perTF)
	w.attachLegacyRead()
}

// attachLegacyRead computes the detector-contract read for every timeframe the
// settings give a window for. A timeframe's expensive stage-one frame is reused
// while its last closed bar and the highest timeframe's last closed bar (the
// source of the prior-week levels) are unchanged; the cheap multi-timeframe
// zone scoring is recomputed from the staged frames.
func (w *SymbolWorker) attachLegacyRead() {
	if w.legacyFrames == nil {
		w.legacyFrames = make(map[market.Timeframe]legacyFrameCache)
	}
	cfg := w.settings.LegacyRead
	var highest market.Timeframe
	highestMinutes := 0
	for tf := range cfg.WindowBars {
		frameContext := w.state.Context.Timeframes[tf]
		if frameContext == nil || len(frameContext.Candles) == 0 {
			continue
		}
		if minutes, _ := tf.Minutes(); minutes > highestMinutes {
			highest, highestMinutes = tf, minutes
		}
	}
	if highestMinutes == 0 {
		return
	}
	highestCandles := w.state.Context.Timeframes[highest].Candles
	weeklyKey := highestCandles[len(highestCandles)-1].Time
	if !w.legacyWeekly.valid || w.legacyWeekly.key != weeklyKey {
		w.legacyWeekly = legacyWeeklyCache{key: weeklyKey, valid: true, levels: legacyread.Weekly(highestCandles, highest, cfg)}
	}
	weekly := w.legacyWeekly.levels
	staged := make(map[market.Timeframe]legacyread.Staged, len(cfg.WindowBars))
	for tf := range cfg.WindowBars {
		frameContext := w.state.Context.Timeframes[tf]
		if frameContext == nil || len(frameContext.Candles) == 0 {
			continue
		}
		last := frameContext.Candles[len(frameContext.Candles)-1].Time
		cached, ok := w.legacyFrames[tf]
		if !ok || cached.lastTime != last || cached.length != len(frameContext.Candles) || cached.weeklyKey != weeklyKey {
			cached = legacyFrameCache{lastTime: last, length: len(frameContext.Candles), weeklyKey: weeklyKey, staged: legacyread.Stage(frameContext.Candles, tf, weekly, cfg)}
			w.legacyFrames[tf] = cached
		}
		staged[tf] = cached.staged
	}
	frames := legacyread.Complete(staged)
	if exec := frames[w.settings.PrimaryTimeframe]; exec != nil {
		exec.Techniques = techniqueInstanceSource(exec, frames[market.H1], w.settings)
		exec.StructuralInstancesAsOf = structuralInstanceSource(exec, w.settings)
	}
	for tf, frame := range frames {
		if tf != w.settings.PrimaryTimeframe {
			frame.Techniques = higherTimeframeInstanceSource(frame, tf, w.settings)
		}
		w.state.Context.Timeframes[tf].Legacy = frame
	}
	read := legacyread.Read(frames, w.settings.PrimaryTimeframe, cfg)
	w.state.Context.Legacy = &read
}

type legacyWeeklyCache struct {
	key    int64
	valid  bool
	levels []session.Level
}

type legacyFrameCache struct {
	lastTime  int64
	length    int
	weeklyKey int64
	staged    legacyread.Staged
}

func (w *SymbolWorker) techniqueZones(original zone.ZoneState) zone.ZoneState {
	candles := w.state.History.For(w.settings.PrimaryTimeframe).Snapshot()
	if len(candles) == 0 {
		return original
	}
	last := candles[len(candles)-1].Time
	if w.techniqueZoneValid && w.techniqueZoneAt == last {
		return w.techniqueZoneState
	}
	w.techniqueZoneState = techniqueZoneState(candles, original, w.settings.TechniqueZones)
	w.techniqueZoneAt, w.techniqueZoneValid = last, true
	return w.techniqueZoneState
}

// technicalContext assembles the policy-input facts for the bar that just
// closed: the canonical ATR of that bar's own timeframe, that bar's
// close as the geometric reference, and the engine's structural bias. Returns
// nil — never a placeholder — when the ATR series is not yet available, so a
// consumer sees "unavailable" and fails closed instead of guessing.
func (w *SymbolWorker) technicalContext(event marketdata.BarEvent, strategyID opportunity.StrategyID, direction market.Direction, entryLow, entryHigh float64, formedAt int64, reaction *opportunity.ReactionConfirmation) *opportunity.TechnicalContext {
	atrSeries := w.state.Measurements.ATR(event.Timeframe)
	if len(atrSeries) == 0 {
		return nil
	}
	atr := atrSeries[len(atrSeries)-1]
	if !(atr > 0) || !(event.Candle.Close > 0) {
		return nil
	}
	facts := &opportunity.TechnicalContext{
		ATR: atr, ReferencePrice: event.Candle.Close, ReferenceTime: event.Candle.Time,
	}
	// The AMD context is the snapshot of the timeframe that observed the setup,
	// not the primary timeframe's: an M1 scalp or an H1 key level must not read an
	// unrelated timeframe's phase. A timeframe with no snapshot carries none.
	if tf := w.state.Context.Timeframes[event.Timeframe]; tf != nil && tf.MAD.Version > 0 && tf.MAD.Phase != "" {
		snapshot := tf.MAD
		affinity := mad.Affinity(snapshot, string(direction), string(strategyID))
		relation := mad.Relate(snapshot, mad.Setup{
			Strategy: string(strategyID), Direction: string(direction), FormedAt: formedAt,
			ObservedAt: event.Candle.Time, ObservedTimeframe: event.Timeframe,
		}, w.settings.MAD)
		facts.MAD = madTechnicalContext(snapshot, affinity.Final, relation)
	}
	if bias := w.state.Context.Bias; bias.Direction.IsValid() {
		facts.BiasDirection = bias.Direction
		facts.BiasLayer = bias.Layer.String()
	}
	facts.HigherTimeframes = ClosedHigherTimeframeBiases(&w.state.Context, event.Timeframe, event.Candle.Time, w.settings.Momentum)
	if reaction != nil {
		confirmed := *reaction
		facts.Confirmation = &confirmed
	}
	// Candle Confirmation V2 is descriptive technical evidence. Use only the
	// closed bars already owned by the engine and the candidate's structural
	// entry band; never fetch a new quote or let this score gate eligibility.
	if bars := w.state.History.For(event.Timeframe).Snapshot(); len(bars) > 0 {
		low, high := entryLow, entryHigh
		facts.CandleEvidence = candle.EvaluateWithConfig(bars, string(direction), atr, func() float64 {
			if direction == market.Buy {
				return low
			}
			return high
		}(), &low, &high, w.settings.Candle)
	}

	return facts
}

func madTechnicalContext(snapshot mad.Snapshot, affinity float64, relation mad.Relation) *opportunity.MADContext {
	ctx := &opportunity.MADContext{
		Version: snapshot.Version, Phase: snapshot.Phase, Confidence: snapshot.Confidence,
		Affinity: affinity, Direction: snapshot.ManipulationDirection,
		SweepSide: snapshot.SweepSide, Reclaim: snapshot.Reclaim, ReasonCode: snapshot.ReasonCode,
		RangeQualityATR:     snapshot.RangeQualityATR,
		BreakDistanceATR:    measuredPointer(snapshot, "break_distance_atr"),
		DisplacementATR:     measuredPointer(snapshot, "displacement_atr"),
		SweepPenetrationATR: measuredPointer(snapshot, "sweep_penetration_atr"),
		ReclaimDepthATR:     measuredPointer(snapshot, "reclaim_depth_atr"),
		Timeframe:           string(snapshot.Timeframe), Active: snapshot.Active, ObservedAt: snapshot.ObservedAt,
		Relation: relation.Status, RelationReasons: append([]string(nil), relation.Reasons...), EvidenceIDs: append([]string(nil), relation.EvidenceIDs...),
	}
	if ctx.Direction == "" {
		ctx.Direction = snapshot.ExpansionDirection
	}
	if value, ok := snapshot.Measured["accepted_closes"]; ok {
		count := int(value)
		ctx.AcceptanceCloses = &count
	}
	if a := snapshot.Asia; a != nil {
		ctx.Range = &opportunity.MADRange{
			ID: a.ID, Kind: "asia", Timeframe: string(a.Timeframe), High: a.High, Low: a.Low,
			FormedFrom: a.Start, SealedAt: a.SealedAt, BarCount: a.BarCount, ExpectedBars: a.ExpectedBars,
		}
	}
	if q := snapshot.Sequence; q != nil {
		seq := &opportunity.MADSequence{
			ID: q.ID, Status: q.Status, Stages: append([]string(nil), q.Stages...), Direction: q.Direction,
			InvalidationReason: q.InvalidationReason, Note: q.Note,
		}
		if sw := q.Sweep; sw != nil {
			seq.SweepSide, seq.SweptLevel, seq.SweepAt, seq.ReclaimAt = sw.Side, sw.Level, sw.At, sw.ReclaimAt
			seq.SweepPenetrationATR, seq.ReclaimDepthATR = sw.PenetrationATR, sw.ReclaimDepthATR
		}
		if ex := q.Expansion; ex != nil {
			seq.ExpansionDirection, seq.ExpansionBasis = ex.Direction, ex.Basis
			seq.ExpansionStartedAt, seq.ExpansionConfirmedAt, seq.ExpansionStrength = ex.StartedAt, ex.ConfirmedAt, ex.Strength
		}
		ctx.Sequence = seq
	}
	return ctx
}

func measuredPointer(snapshot mad.Snapshot, key string) *float64 {
	value, ok := snapshot.Measured[key]
	if !ok {
		return nil
	}
	return &value
}

// arbitrate re-evaluates cross-strategy direction conflict for this
// symbol's full live set on every Apply, not only when a candidate is
// newly created - strategies evaluate on different bar-close cadences
// (most M5, one M1: impulse_pullback),
// so a new candidate on one timeframe can change an already-decided
// candidate's status on another without that other candidate itself
// re-evaluating. Only a changed decision is enqueued for publication;
// see OpportunityPublisher.EnqueueArbitrationDecision's own doc comment
// for why republishing an unchanged decision would be harmless but is
// still avoided (it is a current-status projection, not a once-only
// lifecycle fact — unlike Enqueue/Observe, there is no ledger bookkeeping
// to violate by republishing, only unnecessary Kafka traffic to avoid).
//
// publish mirrors observeTransition's own parameter (event.
// PublishesOpportunity()): nothing is enqueued while publish is false —
// bootstrap/replay must emit zero events, the same contract ResumeLive's
// own doc comment already establishes for opportunity lifecycle events —
// and the diff baseline (lastArbitration) advances only on publishing bars,
// so the first live bar after bootstrap republishes every current decision.
// The first live bar also republishes not_in_play projections.  They are
// normally omitted for resting candidates, but omitting them on restart
// leaves the consumer's old winner/conflict_held status alive forever.
func (w *SymbolWorker) arbitrate(now int64, reference float64, publish bool) {
	live := w.state.Opportunities.Live()
	if len(w.settings.ObserveOnly) > 0 || len(w.settings.ObserveOnlyStructureTimeframes) > 0 {
		executable := make([]opportunity.Candidate, 0, len(live))
		for _, candidate := range live {
			if !w.settings.ObserveOnly[candidate.Strategy] && !w.settings.ObserveOnlyStructureTimeframes[candidate.StructureTimeframe] {
				executable = append(executable, candidate)
			}
		}
		live = executable
	}
	decisions := arbitration.ArbitrateInPlay(live, w.settings.Arbitration, reference)
	fresh := make(map[string]arbitration.Decision, len(decisions))
	var actionable, resting []arbitration.Decision
	for _, d := range decisions {
		fresh[d.CandidateID] = d
		if d.ReasonCode == arbitration.ReasonNotInPlay {
			resting = append(resting, d)
		} else {
			actionable = append(actionable, d)
		}
	}
	if publish {
		firstLiveProjection := len(w.lastArbitration) == 0
		// Publish executable decisions first so a large bootstrap cleanup
		// cannot delay the candidate that can trade now.  Resting decisions
		// are emitted only on the first live projection (to clear stale
		// consumer state) or when a candidate leaves/enters the watched set.
		for _, d := range append(actionable, resting...) {
			previous, ok := w.lastArbitration[d.CandidateID]
			changed := !ok || !decisionEqual(previous, d)
			publishResting := d.ReasonCode != arbitration.ReasonNotInPlay || firstLiveProjection || (ok && previous.ReasonCode != arbitration.ReasonNotInPlay)
			if changed && publishResting {
				w.publisher.EnqueueArbitrationDecision(w.state.Symbol, d.CandidateID, d, now)
			}
		}
	}
	// The diff baseline advances only on live bars. Bootstrap/replay publish
	// nothing, so recording its decisions as "already published" would leave
	// every consumer on whatever status it last stored before this restart
	// (production 2026-10-01: Python kept 77 stale conflict_held statuses
	// because the restarted engine saw "no change"). The first live bar after
	// bootstrap therefore republishes the whole current decision set, with
	// executable decisions queued before resting cleanup.
	if publish {
		w.lastArbitration = fresh
	}
}

// decisionEqual compares two arbitration.Decision values field-by-field —
// Decision is not `==`-comparable (ConflictingWith is a slice).
func decisionEqual(a, b arbitration.Decision) bool {
	if a.Status != b.Status || a.ReasonCode != b.ReasonCode || a.ThesisID != b.ThesisID {
		return false
	}
	if !stringSlicesEqual(a.ConflictingWith, b.ConflictingWith) || !stringSlicesEqual(a.MergedWith, b.MergedWith) {
		return false
	}
	return true
}

func stringSlicesEqual(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func candleTimes(candles []market.Candle) []int64 {
	out := make([]int64, len(candles))
	for i, c := range candles {
		out[i] = c.Time
	}
	return out
}
