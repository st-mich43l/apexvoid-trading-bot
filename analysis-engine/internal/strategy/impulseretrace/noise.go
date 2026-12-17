package impulseretrace

import "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"

// entryWidth is the width of the planned entry band, max(k x ATR, m x spread) in price (PR-MATH1).
func (c Config) entryWidth(atr float64) float64 {
	return strategyutil.NoiseThreshold(c.EntryWidthATR, atr, c.EntryWidthSpreadMultiple, c.SpreadPips*c.PipSize)
}
