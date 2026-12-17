package htfswing

import (
	"sort"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategyutil"
)

// Quality ranks setups. It never vetoes one: every component is reported in the evidence and the overall is their mean. The scales are stated here because they are
// conventions, not measurements: a 1 ATR CHoCH body, 2 R to the first target and 4 R to the last each earn the full component.
type Quality struct {
	Overall    float64
	Components map[string]float64
}

const (
	qualityD1Discount      = "d1_pd_favourable"
	qualitySweep           = "m30_sweep"
	qualityCHoCHBody       = "m30_choch_body_atr"
	qualityConfirmation    = "m5_confirmation"
	qualityPOIStrength     = "h4_poi_strength"
	qualityRoomTP1         = "room_tp1_r"
	qualityRoomFinal       = "room_final_r"
	chochBodyFullATR       = 1.0
	roomTP1FullR           = 2.0
	roomFinalFullR         = 4.0
	confirmationCHoCH      = 1.0
	confirmationPattern    = 0.6
	confirmationWeakerKind = 0.4
)

func (s *Strategy) score(d1 d1Read, p poi, t trigger, c confirmation, targets []Target) Quality {
	comp := map[string]float64{
		// 1 at the discount edge of the D1 range for a BUY (the premium edge for a SELL), 0 at the far edge.
		qualityD1Discount:   strategyutil.Clamp01(1 - d1.pd),
		qualityCHoCHBody:    strategyutil.Clamp01(t.chochBody / chochBodyFullATR),
		qualityPOIStrength:  poiStrength(p),
		qualityRoomTP1:      strategyutil.Clamp01(targets[0].R / roomTP1FullR),
		qualityRoomFinal:    strategyutil.Clamp01(targets[len(targets)-1].R / roomFinalFullR),
		qualityConfirmation: confirmationScore(c.kind),
	}
	if t.swept {
		comp[qualitySweep] = 1
	} else {
		comp[qualitySweep] = 0
	}
	// Summed in name order: a float sum over a map is order-dependent in its last digit, and the published payload is compared byte for byte.
	names := make([]string, 0, len(comp))
	for name := range comp {
		names = append(names, name)
	}
	sort.Strings(names)
	sum := 0.0
	for _, name := range names {
		sum += comp[name]
	}
	return Quality{Overall: sum / float64(len(comp)), Components: comp}
}

func poiStrength(p poi) float64 {
	switch p.zone.Strength.String() {
	case "strong":
		return 1
	case "moderate":
		return 0.66
	default:
		return 0.33
	}
}

func confirmationScore(kind string) float64 {
	switch kind {
	case patternCHoCH:
		return confirmationCHoCH
	case patternSweepReclaim, patternStrongReclaim:
		return confirmationPattern
	default:
		return confirmationWeakerKind
	}
}
