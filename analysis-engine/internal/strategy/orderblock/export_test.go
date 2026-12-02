package orderblock

import "github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"

// ConfirmationForTest exposes what parseConfig made of the confirmation and structure-frame keys (test builds only).
func ConfirmationForTest(params map[string]any) (required, optional bool, frames []market.Timeframe, err error) {
	c, err := parseConfig(params)
	return c.RequireConfirmation, c.CandleConfirmationOptional, c.StructureTimeframes, err
}
