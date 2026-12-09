package engine

import (
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/asiarange"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/breakretest"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/confluencezone"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/crt"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/demand"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/flipzone"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/fvg"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/htfswing"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/ifvg"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/impulsepullback"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/impulseretrace"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/keylevel"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/orderblock"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/rangescalp"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/roundnumber"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/shockretest"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/supply"
	strategytrendline "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy/trendline"
)

// strategyFactories is the composition root — the one place in
// this module that imports a concrete strategy subpackage. internal/
// strategy's own Registry deliberately never does this (see registry.go's
// doc comment: "the registry itself never imports a strategy
// subpackage"), and no other package is permitted to either: engine is
// rank 8, the only rank strictly above every strategy/<name> subpackage's
// own rank 7 (test/architecture/dependency_test.go), so it is the only
// package that CAN import them.
//
// This is a fixed, compile-time-known set, not runtime configuration — a
// catalog entry with `enabled: true` here and no matching key below fails
// analysis-engine startup via strategy.NewRegistry's own fail-closed rule
// ("enabled but has no registered implementation"), never silently
// becomes a no-op. Adding a strategy package later means
// adding one line here, nothing else in this file changes.
var strategyFactories = map[strategy.StrategyID]strategy.Factory{
	supply.ID:            supply.New,
	demand.ID:            demand.New,
	orderblock.ID:        orderblock.New,
	fvg.ID:               fvg.New,
	flipzone.ID:          flipzone.New,
	keylevel.ID:          keylevel.New,
	strategytrendline.ID: strategytrendline.New,
	ifvg.ID:              ifvg.New,
	crt.ID:               crt.New,
	confluencezone.ID:    confluencezone.New,
	breakretest.ID:       breakretest.New,
	impulsepullback.ID:   impulsepullback.New,
	roundnumber.ID:       roundnumber.New,
	asiarange.ID:         asiarange.New,
	shockretest.ID:       shockretest.New,
	rangescalp.ID:        rangescalp.New,
	impulseretrace.ID:    impulseretrace.New,
	htfswing.ID:          htfswing.New,
}

// StrategyFactories is a copy of the composition root's factory map, for the architecture tests (test/architecture) that must build every strategy the engine can
// run. It adds no way to construct one the engine does not.
func StrategyFactories() map[strategy.StrategyID]strategy.Factory {
	out := make(map[strategy.StrategyID]strategy.Factory, len(strategyFactories))
	for id, factory := range strategyFactories {
		out[id] = factory
	}
	return out
}
