package strategyutil

import "math"

// NoiseThreshold is the one formula every strategy threshold of PR-MATH1 reads: the larger of a multiple of the structure timeframe's ATR (k_atr, the distance
// the calibration study measured in ATR; algo-bot/scripts/noise_calibration.py) and a multiple of the spread, so a threshold never falls inside the cost of
// trading it. All four arguments are prices (spread is price, not pips). A NaN or non-positive ATR contributes nothing; the caller decides what a threshold of
// zero means for its own mechanism. Each strategy owns the mechanism the threshold is used in: this function only does the arithmetic.
func NoiseThreshold(kATR, atr, spreadMultiple, spread float64) float64 {
	fromATR, fromSpread := 0.0, 0.0
	if atr > 0 && !math.IsNaN(atr) && kATR > 0 {
		fromATR = kATR * atr
	}
	if spread > 0 && !math.IsNaN(spread) && spreadMultiple > 0 {
		fromSpread = spreadMultiple * spread
	}
	return math.Max(fromATR, fromSpread)
}
