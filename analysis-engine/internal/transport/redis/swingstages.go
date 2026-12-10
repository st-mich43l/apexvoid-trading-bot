package redis

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
)

// swingStagesTTL bounds how long a published stage set is trusted: longer than one M30 bar (the swing plan's stages move on a closed M30 or M5), short enough that
// a stopped engine's set reads as unavailable.
const swingStagesTTL = 20 * time.Minute

// SwingStagesDTO is the HTF swing plan's stage of every live (armed, m30_setup) and recently ended point of interest for one symbol. An armed or waiting plan is
// not an opportunity (it places no order), so it travels beside the live set, not through the opportunity stream: the Algo Bot reads it to tell the owner about
// the plan and to report why one ended. A missing or expired key means "unavailable" and must never be read as "no swing plan".
type SwingStagesDTO struct {
	Symbol      string                     `json:"symbol"`
	GeneratedAt int64                      `json:"generated_at"`
	Stages      []opportunity.SwingContext `json:"stages"`
	// Events are the funnel facts of the last day, each with its own identity; the Algo Bot counts each once.
	Events []opportunity.SwingEvent `json:"events"`
}

// SwingStagesKey is the Redis key one symbol's stage set is published under. Exported so the Python contract test can assert the same literal.
func SwingStagesKey(symbol market.Symbol) string {
	return "analysis:swing_stages:" + strings.ToUpper(string(symbol))
}

// BuildSwingStages is the document for a stage set. Pure so it is testable apart from the Redis write; Stages is never nil.
func BuildSwingStages(symbol market.Symbol, stages []opportunity.SwingContext, events []opportunity.SwingEvent, generatedAt int64) SwingStagesDTO {
	if stages == nil {
		stages = []opportunity.SwingContext{}
	}
	if events == nil {
		events = []opportunity.SwingEvent{}
	}
	return SwingStagesDTO{Symbol: string(symbol), GeneratedAt: generatedAt, Stages: stages, Events: events}
}

// PublishSwingStages writes symbol's current stage set on this Runtime's Redis connection. Like the zone book, a failure is the caller's to log and must never
// interrupt candle ingestion.
func (r *Runtime) PublishSwingStages(ctx context.Context, symbol market.Symbol, stages []opportunity.SwingContext, events []opportunity.SwingEvent, now time.Time) error {
	payload, err := json.Marshal(BuildSwingStages(symbol, stages, events, now.Unix()))
	if err != nil {
		return err
	}
	return r.client.Set(ctx, SwingStagesKey(symbol), payload, swingStagesTTL).Err()
}
