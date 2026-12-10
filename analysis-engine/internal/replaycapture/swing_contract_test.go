package replaycapture_test

import (
	"encoding/json"
	"os"
	"testing"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/transport/kafka"
)

// contracts/analysis/examples/opportunity-htf-swing-payload.json is what the engine publishes for the first executable swing of the synthetic BUY market. The Algo
// Bot's adapter test (algo-bot/tests/test_sw1_swing_lane.py) reads the same file, so neither side can change the shape alone. Regenerate with SW1_UPDATE=1.
const swingPayloadExample = "../../../contracts/analysis/examples/opportunity-htf-swing-payload.json"

func TestSwingKafkaPayloadMatchesTheSharedExample(t *testing.T) {
	run := runSwing(t, buySetup(setupPublished).capture(), nil)
	if len(run.candidates) == 0 {
		t.Fatalf("the engine published no executable swing; refusals %v", run.refusals)
	}
	candidate := run.candidates[0]
	payload := kafka.OpportunityPayloadFromCandidate(candidate, kafka.AlgorithmVersion{Structure: "v2", Liquidity: "v1"})
	got, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	got = append(got, '\n')
	if os.Getenv("SW1_UPDATE") != "" {
		if err := os.WriteFile(swingPayloadExample, got, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(swingPayloadExample)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != string(want) {
		t.Fatalf("the published payload differs from the shared example; regenerate with SW1_UPDATE=1 and re-run the Python contract test\n%s", got)
	}
}
