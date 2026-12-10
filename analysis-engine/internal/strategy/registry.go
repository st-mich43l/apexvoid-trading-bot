package strategy

import (
	"fmt"

	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

// Config is the common, configuration-owned identity of one approved V2
// strategy. Parameters deliberately remains an untyped copy of the rest of
// that strategy's configuration: each concrete strategy owns parsing and
// validation of its own technical thresholds, rather than a generic registry
// inventing shared strategy behavior or defaults.
type Config struct {
	ID         StrategyID
	Version    string
	Enabled    bool
	Parameters map[string]any
}

// Factory constructs one concrete, enabled strategy from its own V3 config.
// Implementations are registered by the composition root once they exist in
// The registry itself never imports a strategy subpackage.
type Factory func(Config) (Strategy, error)

// Evaluation is the deterministic result of handling one closed bar. A
// strategy is deferred until every timeframe it declared is present in the
// canonical MarketContext. It is not an error for a fresh symbol to be
// missing H1 history while M1 bars are already arriving.
type Evaluation struct {
	Candidates []opportunity.Candidate
	Evaluated  []StrategyID
	Deferred   []StrategyID
	// StopBudgetRefused counts, per strategy, the candidates refused in this evaluation because the structural stop exceeded the instrument cap
	// (nil when none). Strategies that apply the stop budget report it through StopBudgetReporter.
	StopBudgetRefused map[StrategyID]int
	// UnsweptRefused counts, per strategy, the candidates refused in this evaluation because the confirming reaction did not sweep the level
	// (nil when none). Strategies that require a sweep report it through UnsweptReporter.
	UnsweptRefused map[StrategyID]int
	// Refusals counts, per strategy, the structures it refused in this evaluation by the strategy's own reason and the timeframe the structure was found
	// on (nil when none). A strategy that owns its refusal reasons reports them through RefusalReporter.
	Refusals map[StrategyID]map[Refusal]int64
	// Zones is, per strategy that reports its zones' lifecycle (ZoneReporter), the verdict of this evaluation on the zones of the frames it read. The engine
	// retires the opportunities resting on a zone the verdict calls terminal (nil when no strategy reported).
	Zones map[StrategyID]opportunity.ZoneLiveness
	// Features counts, per strategy, the features it reported in this evaluation (nil when none).
	Features map[StrategyID]map[Feature]int64
	// SwingStages is the stage of every live (armed, m30_setup) and recently ended point of interest of the swing strategy as of this evaluation; reported is true
	// when the strategy ran (SwingStageReporter). An empty list with reported true means "no live swing setup", which a consumer must tell apart from "not evaluated".
	SwingStages         []opportunity.SwingContext
	SwingEvents         []opportunity.SwingEvent
	SwingStagesReported bool
}

// Refusal is one reason a strategy refused a structure, and the timeframe the structure lives on.
type Refusal struct {
	Reason    string
	Timeframe market.Timeframe
}

// RefusalReporter is implemented by a strategy that counts the structures it refuses, by its own reason codes. The registry drains the counts after every
// Evaluate; a reporter never influences an evaluation.
type RefusalReporter interface {
	TakeRefusals() map[Refusal]int64
}

// ZoneReporter is implemented by a strategy whose opportunities rest on a zone it detects itself (supply, demand, order block, fair value gap). After every
// Evaluate it reports which of those zones are still zones and which it judged finished, so that a zone's lifecycle governs the lifecycle of the
// opportunities on it. ok is false when the strategy read no frame. The registry drains the verdict after every evaluation; a reporter never influences one.
type ZoneReporter interface {
	TakeZoneLiveness() (opportunity.ZoneLiveness, bool)
}

// StopBudgetReporter is implemented by a strategy that refuses a structural stop wider than the instrument cap. The registry drains the count after
// each evaluation so the engine can record it; a strategy that does not implement it reports nothing.
type StopBudgetReporter interface {
	TakeStopBudgetRefusals() int64
}

// Feature is one measured feature a strategy counts per evaluation (Key Level v13: kl_major_levels_in_book by source), and the frame it was read on.
type Feature struct {
	Name, Value string
	Timeframe   market.Timeframe
}

// FeatureReporter is implemented by a strategy that counts features of its own evaluation. The registry drains the counts after every Evaluate; a reporter never
// influences an evaluation.
type FeatureReporter interface {
	TakeFeatures() map[Feature]int64
}

// SwingStageReporter is implemented by the swing strategy: after every Evaluate it reports the stage of each of its points of interest (armed, m30_setup, ended), which
// are plan-card facts and never executable opportunities. The registry drains them; a reporter never influences an evaluation.
type SwingStageReporter interface {
	TakeSwingStages() ([]opportunity.SwingContext, []opportunity.SwingEvent, bool)
}

// UnsweptReporter is implemented by a strategy that refuses a confirmed reaction that did not sweep its level (Key Level, require_reaction_sweep). The
// registry drains the count after each evaluation, apart from the stop-budget count, so the engine can record it.
type UnsweptReporter interface {
	TakeUnsweptRefusals() int64
}

type registeredStrategy struct {
	strategy Strategy
	config   Config
	required map[market.Timeframe]struct{}
}

// Registry contains only enabled concrete strategies. Its order is the
// canonical catalog order, never map iteration order, so replay evaluation is
// reproducible.
type Registry struct {
	strategies []registeredStrategy
}

// KnownIDs is the complete semantic strategy catalog. It is a config
// contract and implementation list: every enabled entry must resolve to its
// own registered factory, while disabled entries remain explicit in config.
func KnownIDs() []StrategyID {
	return append([]StrategyID(nil), knownIDs...)
}

var knownIDs = []StrategyID{
	"key_level",
	"confluence_zone",
	"supply",
	"demand",
	"order_block",
	"fvg",
	"ifvg",
	"crt",
	"flip_zone",
	"trendline",
	"break_retest",
	"impulse_pullback",
	"range_scalp",
	"impulse_retrace",
	"round_number",
	"asia_range",
	"shock_retest",
	"htf_swing",
}

// ValidateConfigs fails closed for unknown, duplicate, malformed, or missing
// catalog entries. Requiring every approved ID makes a future strategy
// rollout an explicit configuration decision instead of a silent default.
func ValidateConfigs(configs []Config) error {
	known := make(map[StrategyID]struct{}, len(knownIDs))
	for _, id := range knownIDs {
		known[id] = struct{}{}
	}
	seen := make(map[StrategyID]struct{}, len(configs))
	for _, cfg := range configs {
		if _, ok := known[cfg.ID]; !ok {
			return fmt.Errorf("strategy: unknown configured strategy %q", cfg.ID)
		}
		if _, duplicate := seen[cfg.ID]; duplicate {
			return fmt.Errorf("strategy: duplicate configuration for %q", cfg.ID)
		}
		seen[cfg.ID] = struct{}{}
		if cfg.Version == "" {
			return fmt.Errorf("strategy: %q requires a strategy version", cfg.ID)
		}
	}
	for _, id := range knownIDs {
		if _, ok := seen[id]; !ok {
			return fmt.Errorf("strategy: missing required configuration for %q", id)
		}
	}
	return nil
}

// NewRegistry validates the complete configured catalog, then constructs only
// enabled strategies. An enabled catalog entry without a factory is
// a startup error, never a silently inactive strategy.
func NewRegistry(configs []Config, factories map[StrategyID]Factory) (*Registry, error) {
	if err := ValidateConfigs(configs); err != nil {
		return nil, err
	}
	byID := make(map[StrategyID]Config, len(configs))
	for _, cfg := range configs {
		byID[cfg.ID] = cloneConfig(cfg)
	}

	registry := &Registry{}
	for _, id := range knownIDs {
		cfg := byID[id]
		if !cfg.Enabled {
			continue
		}
		factory, ok := factories[id]
		if !ok || factory == nil {
			return nil, fmt.Errorf("strategy: %q is enabled but has no registered implementation", id)
		}
		instance, err := factory(cloneConfig(cfg))
		if err != nil {
			return nil, fmt.Errorf("strategy: constructing %q: %w", id, err)
		}
		if instance == nil {
			return nil, fmt.Errorf("strategy: factory for %q returned nil", id)
		}
		if instance.ID() != id {
			return nil, fmt.Errorf("strategy: factory for %q returned strategy ID %q", id, instance.ID())
		}
		required, err := requiredTimeframes(instance)
		if err != nil {
			return nil, fmt.Errorf("strategy: %q: %w", id, err)
		}
		registry.strategies = append(registry.strategies, registeredStrategy{
			strategy: instance,
			config:   cfg,
			required: required,
		})
	}
	return registry, nil
}

// EnabledIDs returns the concrete strategies in deterministic catalog order.
func (r *Registry) EnabledIDs() []StrategyID {
	if r == nil {
		return nil
	}
	ids := make([]StrategyID, len(r.strategies))
	for i, registered := range r.strategies {
		ids[i] = registered.config.ID
	}
	return ids
}

// Evaluate runs only strategies that declared the timeframe which just
// closed. It does not write the OpportunityBook: lifecycle observation and
// publication are deliberately separate responsibilities.
func (r *Registry) Evaluate(ctx *analysiscontext.MarketContext, closed market.Timeframe) (Evaluation, error) {
	if r == nil {
		return Evaluation{}, fmt.Errorf("strategy: nil registry")
	}
	if ctx == nil {
		return Evaluation{}, fmt.Errorf("strategy: nil market context")
	}
	if _, ok := closed.Minutes(); !ok {
		return Evaluation{}, fmt.Errorf("strategy: unrecognized closed timeframe %q", closed)
	}

	result := Evaluation{}
	seenCandidates := make(map[string]StrategyID)
	for _, registered := range r.strategies {
		if _, affected := registered.required[closed]; !affected {
			continue
		}
		perFrame, perFrameStrategy := registered.strategy.(ClosedFrameEvaluator)
		if perFrameStrategy {
			// Each frame of such a strategy stands alone: the frame that closed is the only one it needs.
			if ctx.Timeframes[closed] == nil {
				result.Deferred = append(result.Deferred, registered.config.ID)
				continue
			}
		} else if !hasRequiredTimeframes(ctx, registered.required) {
			result.Deferred = append(result.Deferred, registered.config.ID)
			continue
		}
		var candidates []opportunity.Candidate
		if perFrameStrategy {
			candidates = perFrame.EvaluateClosed(ctx, closed)
		} else {
			candidates = registered.strategy.Evaluate(ctx)
		}
		result.Evaluated = append(result.Evaluated, registered.config.ID)
		if reporter, ok := registered.strategy.(StopBudgetReporter); ok {
			if n := reporter.TakeStopBudgetRefusals(); n > 0 {
				if result.StopBudgetRefused == nil {
					result.StopBudgetRefused = make(map[StrategyID]int)
				}
				result.StopBudgetRefused[registered.config.ID] += int(n)
			}
		}
		if reporter, ok := registered.strategy.(FeatureReporter); ok {
			if taken := reporter.TakeFeatures(); len(taken) > 0 {
				if result.Features == nil {
					result.Features = make(map[StrategyID]map[Feature]int64)
				}
				result.Features[registered.config.ID] = taken
			}
		}
		if reporter, ok := registered.strategy.(UnsweptReporter); ok {
			if n := reporter.TakeUnsweptRefusals(); n > 0 {
				if result.UnsweptRefused == nil {
					result.UnsweptRefused = make(map[StrategyID]int)
				}
				result.UnsweptRefused[registered.config.ID] += int(n)
			}
		}
		if reporter, ok := registered.strategy.(ZoneReporter); ok {
			if liveness, reported := reporter.TakeZoneLiveness(); reported {
				if result.Zones == nil {
					result.Zones = make(map[StrategyID]opportunity.ZoneLiveness)
				}
				result.Zones[registered.config.ID] = liveness
			}
		}
		if reporter, ok := registered.strategy.(SwingStageReporter); ok {
			if stages, events, reported := reporter.TakeSwingStages(); reported {
				result.SwingStages, result.SwingEvents, result.SwingStagesReported = stages, events, true
			}
		}
		if reporter, ok := registered.strategy.(RefusalReporter); ok {
			if taken := reporter.TakeRefusals(); len(taken) > 0 {
				if result.Refusals == nil {
					result.Refusals = make(map[StrategyID]map[Refusal]int64)
				}
				result.Refusals[registered.config.ID] = taken
			}
		}
		for _, candidate := range candidates {
			if err := validateCandidate(candidate, registered, ctx.Symbol); err != nil {
				return Evaluation{}, err
			}
			if previous, duplicate := seenCandidates[candidate.ID]; duplicate {
				return Evaluation{}, fmt.Errorf("strategy: duplicate candidate ID %q from %q and %q in one evaluation", candidate.ID, previous, registered.config.ID)
			}
			seenCandidates[candidate.ID] = registered.config.ID
			result.Candidates = append(result.Candidates, candidate)
		}
	}
	return result, nil
}

func requiredTimeframes(instance Strategy) (map[market.Timeframe]struct{}, error) {
	timeframes := instance.RequiredTimeframes()
	if len(timeframes) == 0 {
		return nil, fmt.Errorf("requires at least one timeframe")
	}
	required := make(map[market.Timeframe]struct{}, len(timeframes))
	for _, tf := range timeframes {
		if _, ok := tf.Minutes(); !ok {
			return nil, fmt.Errorf("declares unrecognized timeframe %q", tf)
		}
		if _, duplicate := required[tf]; duplicate {
			return nil, fmt.Errorf("declares timeframe %q more than once", tf)
		}
		required[tf] = struct{}{}
	}
	return required, nil
}

func hasRequiredTimeframes(ctx *analysiscontext.MarketContext, required map[market.Timeframe]struct{}) bool {
	for tf := range required {
		if ctx.Timeframes[tf] == nil {
			return false
		}
	}
	return true
}

func validateCandidate(candidate opportunity.Candidate, registered registeredStrategy, symbol market.Symbol) error {
	if candidate.Strategy != registered.config.ID {
		return fmt.Errorf("strategy: %q returned candidate for %q", registered.config.ID, candidate.Strategy)
	}
	if candidate.StrategyVersion != registered.config.Version {
		return fmt.Errorf("strategy: %q returned candidate version %q, configured version is %q", registered.config.ID, candidate.StrategyVersion, registered.config.Version)
	}
	if candidate.Symbol != symbol {
		return fmt.Errorf("strategy: %q returned candidate for symbol %q while evaluating %q", registered.config.ID, candidate.Symbol, symbol)
	}
	if err := candidate.Validate(); err != nil {
		return fmt.Errorf("strategy: %q returned invalid candidate %q: %w", registered.config.ID, candidate.ID, err)
	}
	return nil
}

func cloneConfig(cfg Config) Config {
	clone := cfg
	if cfg.Parameters != nil {
		clone.Parameters = make(map[string]any, len(cfg.Parameters))
		for key, value := range cfg.Parameters {
			clone.Parameters[key] = cloneParameter(value)
		}
	}
	return clone
}

func cloneParameter(value any) any {
	switch typed := value.(type) {
	case map[string]any:
		clone := make(map[string]any, len(typed))
		for key, child := range typed {
			clone[key] = cloneParameter(child)
		}
		return clone
	case []any:
		clone := make([]any, len(typed))
		for index, child := range typed {
			clone[index] = cloneParameter(child)
		}
		return clone
	default:
		return value
	}
}
