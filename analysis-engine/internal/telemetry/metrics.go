// Package telemetry measures the engine, per source task §57:
// marketdata/indicator/structure/liquidity/zone/session/fib/keylevel/
// trendline/context/
// snapshot/event durations, event counts, queue age. Labels are symbol+timeframe+phase
// only — bounded sets (the live instrument list and the fixed timeframe
// enum), never a raw candidate ID or price (§57: "do not use unbounded
// metric labels").
//
// A foundational, dependency-free utility (docs/architecture/
// dependency-rules.md, rank 0 alongside internal/market): imports nothing
// internal itself, and — unlike internal/visualization — IS meant to be
// imported by higher-rank packages that need to record their own timing
// (internal/engine does exactly this).
package telemetry

import (
	"sync"
	"time"
)

// Phase names the pipeline stage being timed.
// list.
type Phase string

const (
	PhaseMarketData Phase = "marketdata_update_ms"
	PhaseIndicator  Phase = "indicator_update_ms"
	PhaseStructure  Phase = "structure_update_ms"
	PhaseLiquidity  Phase = "liquidity_update_ms"
	PhaseZone       Phase = "zone_update_ms"
	PhaseTrendline  Phase = "trendline_update_ms"
	PhaseKeyLevel   Phase = "keylevel_update_ms"
	PhaseSession    Phase = "session_update_ms"
	PhaseFib        Phase = "fib_update_ms"
	PhaseContext    Phase = "context_update_ms"
	PhaseSnapshot   Phase = "snapshot_ms"
	PhaseEventTotal Phase = "event_total_ms"

	// PhaseStrategy and PhaseOpportunity are the strategy and opportunity
	// engine strategy evaluation) to this originally-frozen list — the
	// same "one phase per pipeline step" convention every domain above
	// already follows. PhaseStrategy times internal/strategy.Registry.
	// Evaluate; PhaseOpportunity times feeding its resulting Candidates
	// through internal/opportunity.Book (Observe + Expire).
	PhaseStrategy    Phase = "strategy_evaluation_ms"
	PhaseOpportunity Phase = "opportunity_lifecycle_ms"

	// PhaseArbitration is a Phase 2 amendment (cross-strategy conflict
	// resolution moving into analysis-engine): times
	// internal/arbitration.Arbitrate plus the changed-decision diff/
	// enqueue pass, immediately after PhaseOpportunity in the same
	// SymbolWorker.ApplyWithResult pipeline.
	PhaseArbitration Phase = "arbitration_ms"
)

// Counter names an event-count metric — source task §57's "events
// processed, events rejected, duplicate events, out-of-order events" plus
// queue age (recorded as a duration via Record, not a Counter).
type Counter string

const (
	CounterEventsProcessed  Counter = "events_processed"
	CounterEventsRejected   Counter = "events_rejected"
	CounterDuplicateEvents  Counter = "duplicate_events"
	CounterOutOfOrderEvents Counter = "out_of_order_events"
	// CounterConflictEvents is a same-identity-different-payload bar
	// (marketdata.AppendConflict) — deliberately distinct from
	// CounterDuplicateEvents: a conflict is a
	// correction/data-quality event an operator should be able to see,
	// never silently folded into the ordinary/benign duplicate count.
	CounterConflictEvents Counter = "conflict_events"

	// CounterStrategyStopBudgetRefused counts candidates a legacy-family
	// strategy refused because its honest structural stop exceeded the
	// instrument's stop cap (refused, never tightened). Labels stay
	// symbol+timeframe; the per-strategy split is on strategy.Evaluation.
	CounterStrategyStopBudgetRefused Counter = "strategy_stop_budget_refused"

	// CounterStrategyKeyLevelUnsweptRefused counts confirmed Key Level
	// reactions refused because they did not sweep the level (instrument
	// override require_reaction_sweep): the reaction's lowest low (BUY) or
	// highest high (SELL) between the touch and the confirmation was not
	// strictly beyond the reaction band's far edge. Labels are symbol+timeframe.
	CounterStrategyKeyLevelUnsweptRefused Counter = "strategy_key_level_unswept_refused"

	// CounterStrategyRefused counts the structures a strategy that owns its mechanism refused, by the strategy's own reason code (fvg v7: gap_small,
	// displacement_weak, displacement_direction, gap_closed_through, no_rejection, stale_confirmation, no_target_room, entry_at_leg_extreme). Labels: symbol,
	// strategy, the timeframe the structure was found on and the reason, recorded with CountStrategyRefusal. A structure is counted once per evaluation;
	// the counter never blocks an evaluation. It replaces fvg_definition_refused and ob_definition_refused.
	CounterStrategyRefused Counter = "strategy_refused"

	// CounterStrategyFeature counts, for each opportunity a strategy created, the measured features it carries (fvg and order_block v9: prior_sweep, break_kind),
	// by the feature and its value. It is the cheap live tally before outcome labels exist: it describes the published population and never blocks or ranks
	// anything. Labels: symbol, strategy, the structure timeframe, the feature and its value, recorded with CountStrategyFeature.
	CounterStrategyFeature Counter = "strategy_feature"

	// CounterStrategyPublished counts every opportunity a strategy created, by the frame its structure was found on (Q-series, owner rule 23 Nov 2026: setups are found
	// on M5, M15 and H1). Labels: symbol, strategy, structure_tf, recorded with CountStrategyPublished. A tally of what was published; it never blocks anything.
	CounterStrategyPublished Counter = "strategy_published"

	// CounterHistoryShort counts the closed-bar evaluations of a frame whose in-memory history holds fewer bars than its detection window or than the
	// largest lookback an enabled strategy needs on it (analysis_history_short). Labels: symbol, timeframe. It never blocks an evaluation.
	CounterHistoryShort Counter = "analysis_history_short"

	// CounterHistoryGap counts the holes in a frame's closed-bar series inside its detection window, outside the market's weekly closure
	// (analysis_history_gap). A hole is counted once, when it first appears in the window. Labels: symbol, timeframe. It never blocks an evaluation.
	CounterHistoryGap Counter = "analysis_history_gap"

	// CounterOpportunityStructureClosedThrough counts live order block
	// opportunities withdrawn because a close of their structure's own timeframe
	// went beyond the structural far edge (reason code STRUCTURE_CLOSED_THROUGH).
	// Labels: symbol, the structure timeframe and, in the reason label, the
	// strategy id, recorded with CountReason.
	CounterOpportunityStructureClosedThrough Counter = "go_opportunity_structure_closed_through"

	// CounterOpportunityZoneRetired counts live zone opportunities retired because the strategy that detects their zone judged the zone finished (spent,
	// invalidated, closed through, filled) or no longer holds it. Labels: symbol, the zone's timeframe and, in the reason label, the terminal reason code
	// (ZONE_MITIGATED, ZONE_INVALIDATED, STRUCTURE_CLOSED_THROUGH, ZONE_EXPIRED), recorded with CountReason.
	CounterOpportunityZoneRetired Counter = "go_opportunity_zone_retired"

	// Opportunity lifecycle transition counters,
	// one counter per internal/opportunity.TransitionKind an operator can
	// observe (TransitionNoop is deliberately not counted: it carries no
	// new information by construction).
	CounterOpportunitiesCreated     Counter = "opportunities_created"
	CounterOpportunitiesActivated   Counter = "opportunities_activated"
	CounterOpportunitiesDuplicate   Counter = "opportunities_duplicate"
	CounterOpportunitiesInvalidated Counter = "opportunities_invalidated"
	CounterOpportunitiesExpired     Counter = "opportunities_expired"

	// Opportunity Kafka publication counters.
	// Enqueued and (Succeeded + Failed-before-eventual-success) will not
	// match 1:1 during an outage: OpportunityPublisher retries a failed
	// job indefinitely rather than dropping it (see its own doc comment),
	// so one Enqueued job can contribute multiple Failed counts before
	// its own eventual Succeeded count.
	CounterOpportunityPublishEnqueued     Counter = "opportunity_publish_enqueued"
	CounterOpportunityPublishAttempted    Counter = "opportunity_publish_attempted"
	CounterOpportunityPublishSucceeded    Counter = "opportunity_publish_succeeded"
	CounterOpportunityPublishFailed       Counter = "opportunity_publish_failed"
	CounterOpportunityPublishRetried      Counter = "opportunity_publish_retried"
	CounterOpportunityTerminalSuppressed  Counter = "opportunity_terminal_suppressed_unpublished_creation"
	CounterOpportunityOutboxPersistFailed Counter = "opportunity_outbox_persist_failed"
	// CounterOpportunityPublishSuppressed is the S11 shadow-run audit
	// counter for lifecycle transitions reconstructed from bootstrap/replay
	// history. They remain in the in-memory OpportunityBook but are never
	// presented to consumers as a newly observed live opportunity.
	CounterOpportunityPublishSuppressed Counter = "opportunity_publish_suppressed_non_live"
)

// Kafka transport telemetry (kafka_consume_total, kafka_produce_total,
// consumer lag, etc. — source task §38) is deliberately NOT added to this
// Recorder: its dimensions are topic/event_type/result, not
// symbol/timeframe, and forcing them into this Recorder's label shape
// would either misuse the symbol/timeframe slots for something they
// don't mean or require widening this type's key for one caller.
// internal/transport/kafka/metrics.go implements its own small,
// purpose-built recorder using the identical pattern (sync.Mutex + map,
// no external library) for exactly that reason.

type key struct {
	label     string // Phase or Counter, as a string
	symbol    string
	timeframe string
	reason    string // set only by CountReason: a bounded, fixed set per counter
	strategy  string // set only by CountStrategyRefusal and CountStrategyFeature
	value     string // set only by CountStrategyFeature (reason then holds the feature)
}

// Recorder is a concurrency-safe in-process metrics store — deliberately
// no external metrics library (Prometheus/OpenTelemetry): this project's
// own established preference (analysis-engine/go.mod has exactly one
// dependency, yaml.v3) is to reach for a library only when it carries
// real weight, and a bounded-cardinality counter/duration map does not
// need one yet. Exporting Snapshot's content to an external system is a
// later, separate concern.
type Recorder struct {
	mu        sync.Mutex
	durations map[key]time.Duration
	durationN map[key]int64 // sample count per key, so Snapshot can report an average, not just the last value
	counts    map[key]int64
}

// NewRecorder returns an empty Recorder.
func NewRecorder() *Recorder {
	return &Recorder{
		durations: make(map[key]time.Duration),
		durationN: make(map[key]int64),
		counts:    make(map[key]int64),
	}
}

// Record adds one duration sample for phase/symbol/timeframe.
func (r *Recorder) Record(phase Phase, symbol, timeframe string, d time.Duration) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(phase), symbol: symbol, timeframe: timeframe}
	r.durations[k] += d
	r.durationN[k]++
}

// Time starts a duration measurement and returns a func to call when the
// phase completes — the usual `defer rec.Time(...)()` pattern.
func (r *Recorder) Time(phase Phase, symbol, timeframe string) func() {
	start := time.Now()
	return func() { r.Record(phase, symbol, timeframe, time.Since(start)) }
}

// Count increments a counter by n (n may be negative to correct a
// mis-count, though no caller in this codebase does that today).
func (r *Recorder) Count(counter Counter, symbol, timeframe string, n int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(counter), symbol: symbol, timeframe: timeframe}
	r.counts[k] += n
}

// CountReason is Count with one more label, a bounded reason code (the refusal reasons of one counter), for a counter that must say why.
func (r *Recorder) CountReason(counter Counter, symbol, timeframe, reason string, n int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(counter), symbol: symbol, timeframe: timeframe, reason: reason}
	r.counts[k] += n
}

// CountStrategyRefusal counts a structure a strategy refused, by the strategy, the timeframe the structure was found on and the strategy's own reason code
// (CounterStrategyRefused).
func (r *Recorder) CountStrategyRefusal(symbol, strategy, structureTimeframe, reason string, n int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(CounterStrategyRefused), symbol: symbol, timeframe: structureTimeframe, reason: reason, strategy: strategy}
	r.counts[k] += n
}

// CountStrategyPublished counts one created opportunity of a strategy by the frame its structure was found on (CounterStrategyPublished).
func (r *Recorder) CountStrategyPublished(symbol, strategy, structureTimeframe string, n int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(CounterStrategyPublished), symbol: symbol, timeframe: structureTimeframe, strategy: strategy}
	r.counts[k] += n
}

// CountStrategyFeature counts one created opportunity of a strategy carrying a measured feature, by the structure timeframe, the feature and its value
// (CounterStrategyFeature).
func (r *Recorder) CountStrategyFeature(symbol, strategy, structureTimeframe, feature, value string, n int64) {
	r.mu.Lock()
	defer r.mu.Unlock()
	k := key{label: string(CounterStrategyFeature), symbol: symbol, timeframe: structureTimeframe, reason: feature, strategy: strategy, value: value}
	r.counts[k] += n
}

// DurationSample is one Snapshot row for a duration metric.
type DurationSample struct {
	Phase          string
	Symbol         string
	Timeframe      string
	Total, Average time.Duration
	Samples        int64
}

// CountSample is one Snapshot row for a counter metric.
type CountSample struct {
	Counter   string
	Symbol    string
	Timeframe string
	Reason    string // empty unless the counter is recorded with CountReason
	Strategy  string // empty unless the counter is recorded with CountStrategyRefusal or CountStrategyFeature
	Value     string // empty unless the counter is recorded with CountStrategyFeature (Reason is then the feature)
	Count     int64
}

// Snapshot returns a point-in-time, read-only copy of everything recorded
// so far — for tests, benchmarks, and (later, not this task) a real
// export path.
func (r *Recorder) Snapshot() ([]DurationSample, []CountSample) {
	r.mu.Lock()
	defer r.mu.Unlock()
	durations := make([]DurationSample, 0, len(r.durations))
	for k, total := range r.durations {
		n := r.durationN[k]
		var avg time.Duration
		if n > 0 {
			avg = total / time.Duration(n)
		}
		durations = append(durations, DurationSample{
			Phase: k.label, Symbol: k.symbol, Timeframe: k.timeframe,
			Total: total, Average: avg, Samples: n,
		})
	}
	counts := make([]CountSample, 0, len(r.counts))
	for k, c := range r.counts {
		counts = append(counts, CountSample{
			Counter: k.label, Symbol: k.symbol, Timeframe: k.timeframe, Reason: k.reason, Strategy: k.strategy, Value: k.value, Count: c,
		})
	}
	return durations, counts
}

// Merge adds everything other recorded to r. A replay whose result is reused records into its own Recorder once; each caller that asked for the same replay merges it
// into the Recorder it holds.
func (r *Recorder) Merge(other *Recorder) {
	if other == nil || other == r {
		return
	}
	other.mu.Lock()
	durations, durationN, counts := make(map[key]time.Duration, len(other.durations)), make(map[key]int64, len(other.durationN)), make(map[key]int64, len(other.counts))
	for k, v := range other.durations {
		durations[k] = v
	}
	for k, v := range other.durationN {
		durationN[k] = v
	}
	for k, v := range other.counts {
		counts[k] = v
	}
	other.mu.Unlock()
	r.mu.Lock()
	defer r.mu.Unlock()
	for k, v := range durations {
		r.durations[k] += v
	}
	for k, v := range durationN {
		r.durationN[k] += v
	}
	for k, v := range counts {
		r.counts[k] += v
	}
}
