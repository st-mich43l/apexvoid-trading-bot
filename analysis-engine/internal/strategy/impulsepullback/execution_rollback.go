package impulsepullback

// The v5 rollback (evaluation_timeframe: M1). v6 reads no M1: it is evaluated on every closed M5 bar and the reaction is an M5 candle. This file is the ONLY place the
// package names M1 (the architecture test exempts execution*.go), and it exists so that returning to v5 is a configuration change (evaluation_timeframe: M1, one key) and
// not a code revert while the Algo Bot and the replays are re-checked. It is off by default and is to be deleted, with the key, one release after v6 is live.

import (
	analysiscontext "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/context"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// legacyFrameName is the value of evaluation_timeframe that selects the v5 rollback.
const legacyFrameName = "M1"

// evaluationFrame is the frame the strategy is evaluated on: M5 (v6) or, in the rollback, M1.
func evaluationFrame(cfg Config) market.Timeframe {
	if cfg.LegacyM1 {
		return market.M1
	}
	return market.M5
}

// legacyInputs is v5's reading: the closed M5 setup window, the frozen M5 scalp context snapshot (price and M1 ATR of the first M1 bar after the M5 boundary while it is
// fresh), and the newest M1 bars for the confirmation.
func (s *Strategy) legacyInputs(ctx *analysiscontext.MarketContext) (readings, bool) {
	m5tf, m1tf := ctx.Timeframes[market.M5], ctx.Timeframes[market.M1]
	if m5tf == nil || m1tf == nil || len(m5tf.Candles) == 0 || len(m1tf.Candles) == 0 {
		s.countRefusal(refusedNoFrames, 0, "")
		return readings{}, false
	}
	cfg := s.cfg
	m1All := m1tf.Candles
	now := m1All[len(m1All)-1].Time
	closeAt := now + 60
	m5 := closedBy(m5tf.Candles, closeAt, 5, cfg.SetupWindowBars)
	m1 := m1All
	if len(m1) > cfg.ConfirmationWindowBars {
		m1 = m1[len(m1)-cfg.ConfirmationWindowBars:]
	}
	if len(m5) == 0 || len(m1) == 0 {
		s.countRefusal(refusedNoFrames, now, "")
		return readings{}, false
	}
	c, ok := strategyutil.BuildScalpContext(strategyutil.ScalpContextConfig{
		PipSize: cfg.PipSize, ContextMaxAgeSeconds: cfg.ContextMaxAgeSeconds, ContextATRBars: cfg.ContextATRBars,
		ActiveRangeBars: cfg.ActiveRangeBars, ConfirmationWindowBars: cfg.ConfirmationWindowBars,
	}, m5, m1All, now)
	if !ok {
		s.countRefusal(refusedNoContext, now, "")
		return readings{}, false
	}
	return readings{m5: m5, c: c, referenceATR: max(c.M1ATR, cfg.PipSize*3), bandATR: c.M1ATR, confirm: m1, now: now}, true
}
