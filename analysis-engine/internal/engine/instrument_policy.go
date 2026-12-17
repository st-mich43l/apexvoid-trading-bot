package engine

import (
	"fmt"

	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/config"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/market"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/opportunity"
	"github.com/st-mich43l/apexvoid-trading-bot/analysis-engine/internal/strategy"
)

// detectorStopMaxPips is the stop cap a detector is given: the resolved instrument cap, or 0 (no cap, nothing refused for being wide) when the instrument lets a wide
// structure through (PR-SL60). The cap itself stays the published envelope hint (computeStopEnvelope).
func (s *Settings) detectorStopMaxPips() float64 {
	if s.InstrumentStopWideAllowed {
		return 0
	}
	return s.InstrumentStopMaxPips
}

// detectorDeepEntryMinimumWidthPips is the narrowest band a detector may cut to fit the cap (PR-E1). With no cap there is nothing to cut to, so it is 0 (deep entry off).
func (s *Settings) detectorDeepEntryMinimumWidthPips() float64 {
	if s.InstrumentStopWideAllowed {
		return 0
	}
	return s.InstrumentDeepEntryMinimumWidthPips
}

// ApplyInstrument sets every per-symbol field of Settings (LoadSettings is
// symbol-agnostic): the instrument geometry and its defended-level policy.
func ApplyInstrument(settings *Settings, doc *config.Document, symbol string) error {
	geometry, err := doc.GeometryFor(symbol)
	if err != nil {
		return fmt.Errorf("loading instrument geometry for %s: %w", symbol, err)
	}
	levels, buffer, err := doc.DefendedLevelsFor(symbol)
	if err != nil {
		return fmt.Errorf("loading defended levels for %s: %w", symbol, err)
	}
	settings.Geometry = geometry
	stopMinPips, stopMaxPips, err := doc.StopEnvelopeFor(symbol)
	if err != nil {
		return fmt.Errorf("loading stop envelope for %s: %w", symbol, err)
	}
	settings.InstrumentStopMinPips = stopMinPips
	settings.InstrumentStopMaxPips = stopMaxPips
	refuseWide, err := doc.StopEnvelopeRefuseWideFor(symbol)
	if err != nil {
		return fmt.Errorf("loading stop envelope for %s: %w", symbol, err)
	}
	settings.InstrumentStopWideAllowed = !refuseWide
	if settings.InstrumentDeepEntryMinimumWidthPips, err = doc.DeepEntryMinimumWidthPipsFor(symbol); err != nil {
		return err
	}
	if settings.InstrumentEntryZoneMinimumWidthPips, err = doc.EntryZoneMinimumWidthPipsFor(symbol); err != nil {
		return err
	}
	settings.InstrumentStopEnvelopeConfigured = true
	if settings.InstrumentSpreadPips, err = calibratedSpreadPips(doc, symbol); err != nil {
		return err
	}
	settings.TechniqueZones.Technique.PipSize = geometry.PipSize
	// MAD's sweep tolerance floor is one pip of the instrument (the frozen
	// classifier received the symbol's own pip size), not the global default.
	settings.MAD.PipSize = geometry.PipSize
	if entryMax, ok, err := doc.InstrumentValue(symbol, "price_scale", "fvg_entry_max_width_price"); err != nil {
		return err
	} else if ok {
		switch v := entryMax.(type) {
		case float64:
			settings.TechniqueZones.Technique.FVGEntryMaxWidthPrice = v
		case int:
			settings.TechniqueZones.Technique.FVGEntryMaxWidthPrice = float64(v)
		default:
			return fmt.Errorf("instrument %s: fvg_entry_max_width_price must be a number, got %T", symbol, entryMax)
		}
	}
	settings.LegacyRead.PipSize = geometry.PipSize
	settings.LegacyRead.RoundStep = settings.KeyLevel.RoundStep
	if roundStep, ok, err := doc.InstrumentValue(symbol, "price_scale", "round_step"); err != nil {
		return err
	} else if ok {
		switch v := roundStep.(type) {
		case float64:
			settings.LegacyRead.RoundStep = v
		case int:
			settings.LegacyRead.RoundStep = float64(v)
		default:
			return fmt.Errorf("instrument %s: round_step must be a number, got %T", symbol, roundStep)
		}
	}
	settings.DefendedLevels = levels
	settings.DefendedLevelBuffer = buffer
	if err := applyTechniqueGeometry(settings, doc, symbol); err != nil {
		return err
	}
	applyCRTGeometry(settings)
	applyLegacyDetector(settings)
	applyCandleConfirmation(settings)
	applyOwnedScale(settings)
	applyBreakRetestGeometry(settings)
	applyIFVGGeometry(settings)
	applyConfluenceZoneGeometry(settings)
	applyLegacyStopBudget(settings)
	applyHTFSwingGeometry(settings)
	applyNoiseSpread(settings)
	applyTradingDay(settings)
	if err := applyScalpLane(settings, doc, symbol); err != nil {
		return err
	}
	if err := applyQualityBarrierPolicy(settings, doc, symbol); err != nil {
		return err
	}
	if err := applyObserveOnly(settings, doc, symbol); err != nil {
		return err
	}
	return applyKeyLevelOverrides(settings, doc, symbol)
}

// applyCRTGeometry supplies the per-instrument facts CRT v3 reads: the pip size
// its sweep and reclaim thresholds are expressed in, the entry-width cap, and
// the instrument's execution stop cap (0 until ApplyInstrument sets it). CRT
// rejects a setup whose honest structural risk exceeds that cap instead of
// tightening the stop into the sweep wick. The legacy reaction leaves are still
// injected because the shared confluence rubric is parsed from them.
func applyCRTGeometry(settings *Settings) {
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "crt" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+6)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["technique_window_bars"] = float64(settings.TechniqueZones.WindowBars)
		params["pip_size"] = settings.TechniqueZones.Technique.PipSize
		// Only a RESOLVED instrument stop cap is injected: before an instrument is
		// applied it is zero, and zero must not read as "a cap of zero pips".
		if limit := settings.detectorStopMaxPips(); limit > 0 {
			params["execution_stop_max_pips"] = limit
		}
		// The floor is read by the quality score only (room against the stop execution widens a tighter structural stop to); the detector decides on the
		// structural stop and the cap alone.
		if settings.InstrumentStopMinPips > 0 {
			params["execution_stop_min_pips"] = settings.InstrumentStopMinPips
		}
		// PR-CRT4 (v4 reclaim_leg): the leg is fitted with the instrument stop budget (strategyutil.StopBudget.Fit needs the pip size it measures in and the
		// deep-entry minimum width) and refused below the instrument's minimum entry zone by CRT itself, before the engine's own check would.
		if settings.Geometry.PipSize > 0 && (settings.InstrumentStopMaxPips > 0 || settings.InstrumentStopMinPips > 0) {
			params["execution_pip_size"] = settings.Geometry.PipSize
		}
		if deep := settings.detectorDeepEntryMinimumWidthPips(); deep > 0 {
			params["deep_entry_minimum_width_pips"] = deep
		}
		if settings.InstrumentEntryZoneMinimumWidthPips > 0 {
			params["entry_zone_minimum_width_pips"] = settings.InstrumentEntryZoneMinimumWidthPips
		}
		params["reaction_lookback_bars"] = 3.0
		params["engulfing_minimum_range_atr"] = 0.5
		settings.Strategies[i].Parameters = params
	}
}

// applyBreakRetestGeometry gives Break & Retest the resolved instrument stop cap,
// so a structure-based stop that exceeds the execution envelope is refused by
// the detector (never tightened) rather than discovered at execution. It is
// idempotent. Only a RESOLVED cap is injected: before an instrument is applied
// the cap is zero, and zero must not read as "a cap of zero pips".
func applyBreakRetestGeometry(settings *Settings) {
	if settings.InstrumentStopMaxPips <= 0 {
		return
	}
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "break_retest" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+4)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if limit := settings.detectorStopMaxPips(); limit > 0 {
			params["execution_stop_max_pips"] = limit
		}
		// The floor is read by the quality score only (room against the stop execution widens a tighter structural stop to).
		if settings.InstrumentStopMinPips > 0 {
			params["execution_stop_min_pips"] = settings.InstrumentStopMinPips
		}
		// S4 (v5 widen_to_minimum_zone): the retest band is widened to the instrument's minimum entry zone and fitted with the stop budget, which needs the pip size it
		// measures in, the deep-entry minimum width and the minimum entry zone. Read only when widen_to_minimum_zone is true; v4 ignores them.
		if settings.Geometry.PipSize > 0 {
			params["execution_pip_size"] = settings.Geometry.PipSize
		}
		if deep := settings.detectorDeepEntryMinimumWidthPips(); deep > 0 {
			params["deep_entry_minimum_width_pips"] = deep
		}
		if settings.InstrumentEntryZoneMinimumWidthPips > 0 {
			params["entry_zone_minimum_width_pips"] = settings.InstrumentEntryZoneMinimumWidthPips
		}
		settings.Strategies[i].Parameters = params
	}
}

// applyIFVGGeometry gives iFVG the resolved instrument stop cap, so a structure-based
// stop that exceeds the execution envelope is refused by the detector (never
// tightened) rather than discovered at execution. It is idempotent. Only a RESOLVED
// cap is injected: before an instrument is applied the cap is zero, and zero must
// not read as "a cap of zero pips".
func applyIFVGGeometry(settings *Settings) {
	if settings.InstrumentStopMaxPips <= 0 {
		return
	}
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "ifvg" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+5)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if limit := settings.detectorStopMaxPips(); limit > 0 {
			params["execution_stop_max_pips"] = limit
		}
		// The floor and the pip size it is measured in are read by the quality score only (room against the stop execution widens a tighter structural stop
		// to); the detector decides on the structural stop and the cap alone.
		if settings.InstrumentStopMinPips > 0 && settings.Geometry.PipSize > 0 {
			params["execution_stop_min_pips"] = settings.InstrumentStopMinPips
			params["execution_pip_size"] = settings.Geometry.PipSize
		}
		// S3 (v4 widen_to_minimum_zone): the entry band is widened to the instrument's minimum entry zone and fitted with the stop budget, which needs the pip size it
		// measures in, the deep-entry minimum width and the minimum entry zone. Read only when widen_to_minimum_zone is true; v3 ignores them.
		if settings.Geometry.PipSize > 0 {
			params["execution_pip_size"] = settings.Geometry.PipSize
		}
		if deep := settings.detectorDeepEntryMinimumWidthPips(); deep > 0 {
			params["deep_entry_minimum_width_pips"] = deep
		}
		if settings.InstrumentEntryZoneMinimumWidthPips > 0 {
			params["entry_zone_minimum_width_pips"] = settings.InstrumentEntryZoneMinimumWidthPips
		}
		settings.Strategies[i].Parameters = params
	}
}

// applyHTFSwingGeometry gives the HTF swing plan the instrument facts it measures in: the pip size (its minimum zone width and the plan's stop distance are
// pips) and the instrument's minimum entry zone. It injects NO stop cap: the swing stop is the technical invalidation, bounded by the plan's own
// max_stop_d1_atr gate, never by the intraday execution envelope. It is idempotent.
func applyHTFSwingGeometry(settings *Settings) {
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "htf_swing" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+2)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if settings.Geometry.PipSize > 0 {
			params["execution_pip_size"] = settings.Geometry.PipSize
		}
		if settings.InstrumentEntryZoneMinimumWidthPips > 0 {
			params["entry_zone_minimum_width_pips"] = settings.InstrumentEntryZoneMinimumWidthPips
		}
		settings.Strategies[i].Parameters = params
	}
}

// applyConfluenceZoneGeometry gives Confluence Zone v3 the resolved instrument stop
// cap and floor (the execution layer widens a stop tighter than the floor, so
// reward:risk is judged against that stop), so a stop beyond the supporting structures and the reaction's own extreme
// that exceeds the execution envelope is refused by the detector (never tightened
// into the structure or the wick). It is idempotent. Only a RESOLVED cap is
// injected: before an instrument is applied the cap is zero, and zero must not
// read as "a cap of zero pips".
func applyConfluenceZoneGeometry(settings *Settings) {
	if settings.InstrumentStopMaxPips <= 0 {
		return
	}
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "confluence_zone" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+1)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if limit := settings.detectorStopMaxPips(); limit > 0 {
			params["execution_stop_max_pips"] = limit
		}
		if settings.InstrumentStopMinPips > 0 {
			params["execution_stop_min_pips"] = settings.InstrumentStopMinPips
		}
		if deep := settings.detectorDeepEntryMinimumWidthPips(); deep > 0 {
			params["deep_entry_minimum_width_pips"] = deep
		}
		settings.Strategies[i].Parameters = params
	}
}

// legacyStopBudgetStrategies are the legacy-family strategies that publish a structural stop. Each refuses a stop wider than the instrument cap
// (never tightened) and marks the others as inside the budget or below the floor.
var legacyStopBudgetStrategies = map[strategy.StrategyID]bool{
	"key_level": true, "supply": true, "demand": true, "order_block": true, "fvg": true, "flip_zone": true, "trendline": true,
	// The XAU scalp strategies publish a structural stop of their own, so they refuse one above the instrument cap the same way.
	"round_number": true, "asia_range": true, "shock_retest": true,
}

// applyLegacyStopBudget gives the legacy-family strategies the resolved instrument stop envelope and the pip size to measure it in, the same mechanism
// CRT, Break & Retest, iFVG and Confluence Zone use, so an honest structural stop above the cap is refused by the detector instead of being rescued at
// execution by a deeper entry. It is idempotent. Only a RESOLVED envelope is injected: before an instrument is applied the cap is zero, and zero must not
// read as "a cap of zero pips". The pip size travels under its own key (execution_pip_size): pip_size feeds the technique geometry, and a budget must not
// change which zones a strategy decides on.
func applyLegacyStopBudget(settings *Settings) {
	if settings.InstrumentStopMaxPips <= 0 || !(settings.Geometry.PipSize > 0) {
		return
	}
	for i := range settings.Strategies {
		if !legacyStopBudgetStrategies[settings.Strategies[i].ID] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+3)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if limit := settings.detectorStopMaxPips(); limit > 0 {
			params["execution_stop_max_pips"] = limit
		}
		if settings.InstrumentStopMinPips > 0 {
			params["execution_stop_min_pips"] = settings.InstrumentStopMinPips
		}
		params["execution_pip_size"] = settings.Geometry.PipSize
		if deep := settings.detectorDeepEntryMinimumWidthPips(); deep > 0 {
			params["deep_entry_minimum_width_pips"] = deep
		}
		if settings.InstrumentEntryZoneMinimumWidthPips > 0 {
			params["entry_zone_minimum_width_pips"] = settings.InstrumentEntryZoneMinimumWidthPips // the planner never offers an entry whose band would be narrower
		}
		settings.Strategies[i].Parameters = params
	}
}

// WithRefusedWideStops puts back the stop envelope a standard XAU structure was held to before PR-SL60: the detectors refuse a structural stop wider than the resolved
// instrument cap and cut a wide entry band to fit it (“deepEntryMinimumWidthPips“ is the narrowest band they may cut to; 0 keeps the configured one). It is the rollback
// the configuration offers (“stop_envelope.refuse_wide: true“) written as code, for the tests and studies that pin the detectors' behaviour under that cap. An instrument
// that already refuses wide structures (every FX pair) is left exactly as configured.
func WithRefusedWideStops(settings *Settings, deepEntryMinimumWidthPips float64) {
	if !settings.InstrumentStopWideAllowed {
		return
	}
	settings.InstrumentStopWideAllowed = false
	if deepEntryMinimumWidthPips > 0 {
		settings.InstrumentDeepEntryMinimumWidthPips = deepEntryMinimumWidthPips
	}
	applyCRTGeometry(settings)
	applyBreakRetestGeometry(settings)
	applyIFVGGeometry(settings)
	applyConfluenceZoneGeometry(settings)
	applyLegacyStopBudget(settings)
}

// WithoutLegacyStopBudget removes the stop budget applyLegacyStopBudget injected, leaving the legacy-family strategies exactly as an engine with no
// resolved instrument envelope would run them. The parity replays use it: they prove decisions against a frozen Python publisher that had no stop
// budget, and a refused candidate there would be a difference of policy, not of detection.
func WithoutLegacyStopBudget(settings *Settings) {
	for i := range settings.Strategies {
		if !legacyStopBudgetStrategies[settings.Strategies[i].ID] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters))
		for k, v := range settings.Strategies[i].Parameters {
			switch k {
			case "execution_stop_max_pips", "execution_stop_min_pips", "execution_pip_size", "deep_entry_minimum_width_pips", "entry_zone_minimum_width_pips":
			default:
				params[k] = v
			}
		}
		settings.Strategies[i].Parameters = params
	}
}

// WithoutKeyLevelSweepRequirement removes the Key Level require_reaction_sweep override, leaving Key Level exactly as the frozen Python publisher ran
// it, which had no such rule. The parity replays use it (replaycapture.Options.WithoutStopBudget): a refused unswept reaction there would be a
// difference of policy, not of detection.
func WithoutKeyLevelSweepRequirement(settings *Settings) {
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "key_level" {
			continue
		}
		if _, present := settings.Strategies[i].Parameters["require_reaction_sweep"]; !present {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters))
		for k, v := range settings.Strategies[i].Parameters {
			if k != "require_reaction_sweep" {
				params[k] = v
			}
		}
		settings.Strategies[i].Parameters = params
	}
}

// applyTradingDay gives Round Number and Range Scalp (its daily signal cap) the session calendar's daily rollover hour, so "one episode per handle per side per trading day" rolls over
// where the session levels do. It is idempotent.
func applyTradingDay(settings *Settings) {
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "round_number" && settings.Strategies[i].ID != "range_scalp" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+1)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["trading_day_rollover_utc_hour"] = float64(settings.Session.DailyRolloverUTCHour)
		settings.Strategies[i].Parameters = params
	}
}

// techniqueStrategies are the zone strategies whose confirmed reactions pass
// the legacy technique validation.
var techniqueStrategies = map[strategy.StrategyID]bool{
	"supply": true, "demand": true, "order_block": true, "fvg": true, "ifvg": true,
}

// applyTechniqueGeometry gives those strategies the instrument's pip size. Their entry-width cap is no longer an instrument constant (price_scale.fvg_entry_max_width_price):
// since PR-MATH1 each strategy reads max(k x ATR, m x spread) of its own parameters, and the price_scale key is read only by the legacy detectors.
func applyTechniqueGeometry(settings *Settings, doc *config.Document, symbol string) error {
	for i := range settings.Strategies {
		if !techniqueStrategies[settings.Strategies[i].ID] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+1)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["pip_size"] = settings.Geometry.PipSize
		settings.Strategies[i].Parameters = params
	}
	return nil
}

// applyKeyLevelOverrides carries Python's per-instrument Key Level quality
// rules into this symbol's strategy parameters. Added for GBPJPY on 2026-08-25
// after Key Level went 0/4 (-118 pips): at least 3 touches
// (overrides.analysis.levels.minimum_key_touches) and an explicit role, i.e.
// skip levels whose support/resistance role is still ambiguous
// (overrides.auto_algo.strategies.reaction.key_level.require_explicit_role).
// require_reaction_sweep (XAU, docs/strategies/keylevel-sweep-first.md) publishes a confirmed reaction only when it swept the level.
// level_model (XAU: major, PR-KL13) makes Key Level walk its own major-level book instead of every swing cluster.
// The override tree's key_level.min_grade is not carried: nothing in the
// Python runtime ever read it.
func applyKeyLevelOverrides(settings *Settings, doc *config.Document, symbol string) error {
	touches, hasTouches, err := doc.InstrumentOverride(symbol, "analysis", "levels", "minimum_key_touches")
	if err != nil {
		return err
	}
	explicit, hasExplicit, err := doc.InstrumentOverride(symbol, "auto_algo", "strategies", "reaction", "key_level", "require_explicit_role")
	if err != nil {
		return err
	}
	sweep, hasSweep, err := doc.InstrumentOverride(symbol, "auto_algo", "strategies", "reaction", "key_level", "require_reaction_sweep")
	if err != nil {
		return err
	}
	model, hasModel, err := doc.InstrumentOverride(symbol, "auto_algo", "strategies", "reaction", "key_level", "level_model")
	if err != nil {
		return err
	}
	majorSweep, hasMajorSweep, err := doc.InstrumentOverride(symbol, "auto_algo", "strategies", "reaction", "key_level", "major_sweep_mode")
	if err != nil {
		return err
	}
	if !hasTouches && !hasExplicit && !hasSweep && !hasModel && !hasMajorSweep {
		return nil
	}
	if hasTouches {
		switch v := touches.(type) {
		case int:
			settings.LegacyRead.FrameLevelMinimumTouches = v
		case float64:
			settings.LegacyRead.FrameLevelMinimumTouches = int(v)
		}
	}
	for i := range settings.Strategies {
		if settings.Strategies[i].ID != "key_level" {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+2)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		if hasTouches {
			switch v := touches.(type) {
			case int:
				params["minimum_touches"] = float64(v)
			case float64:
				params["minimum_touches"] = v
			default:
				return fmt.Errorf("instrument %s: minimum_key_touches must be a number, got %T", symbol, touches)
			}
		}
		if hasExplicit {
			b, ok := explicit.(bool)
			if !ok {
				return fmt.Errorf("instrument %s: require_explicit_role must be a boolean, got %T", symbol, explicit)
			}
			params["require_explicit_role"] = b
		}
		if hasSweep {
			b, ok := sweep.(bool)
			if !ok {
				return fmt.Errorf("instrument %s: require_reaction_sweep must be a boolean, got %T", symbol, sweep)
			}
			params["require_reaction_sweep"] = b
		}
		// PR-KL13: level_model (XAU: major) selects the levels Key Level walks.
		if hasModel {
			m, ok := model.(string)
			if !ok {
				return fmt.Errorf("instrument %s: level_model must be a string, got %T", symbol, model)
			}
			params["level_model"] = m
		}
		// PR-KL15: major_sweep_mode (XAU: optional) decides whether require_reaction_sweep applies at major levels.
		if hasMajorSweep {
			m, ok := majorSweep.(string)
			if !ok {
				return fmt.Errorf("instrument %s: major_sweep_mode must be a string, got %T", symbol, majorSweep)
			}
			params["major_sweep_mode"] = m
		}
		settings.Strategies[i].Parameters = params
	}
	return nil
}

// BlockedByDefendedLevel reports whether a candidate must never be opened
// because it buys into a price an authority defends.
//
// 2026 USDJPY: Japan/the US ran a record joint intervention when the pair
// breached 160, and intervention sells USDJPY, so the asymmetric risk is a
// LONG into that ceiling. A SELL near the level is aligned with the
// intervention and stays eligible; only a BUY whose entry zone lies within
// the buffer of a defended level is blocked. (The buffer is deliberately
// narrow: a symmetric 100-pip band once blocked every plan, SELLs included,
// at 159.4.)
func (s Settings) BlockedByDefendedLevel(c opportunity.Candidate) (float64, bool) {
	if c.Direction == market.Sell || len(s.DefendedLevels) == 0 || !(s.DefendedLevelBuffer > 0) {
		return 0, false
	}
	for _, level := range s.DefendedLevels {
		distance := 0.0
		switch {
		case level < c.Entry.Low:
			distance = c.Entry.Low - level
		case level > c.Entry.High:
			distance = level - c.Entry.High
		}
		if distance <= s.DefendedLevelBuffer+1e-9 { // tolerance for binary price noise at the exact edge
			return level, true
		}
	}
	return 0, false
}

// legacyDetectorStrategies are the strategies whose decision is the frozen
// detector contract's and which therefore share its thresholds.
var legacyDetectorStrategies = map[string]bool{
	"break_retest": true, "key_level": true,
	// The technique publishers (technique_detectors.py) qualify through the same contract.
	"ifvg": true, "crt": true, "confluence_zone": true, "flip_zone": true, "trendline": true,
	// The XAU scalp strategies read the shared confluence rubric and instrument scale the same way CRT does.
	"round_number": true, "asia_range": true, "shock_retest": true,
}

// ownedMechanismStrategies are the strategies that own their thresholds in their own analysis.strategies block (no analysis.detector, no shared technique
// settings) and so receive only the instrument scale and the shared confluence rubric from the engine.
var ownedMechanismStrategies = map[strategy.StrategyID]bool{"fvg": true, "order_block": true, "supply": true, "demand": true}

// applyOwnedScale gives those strategies the two things they must not own: the instrument scale (pip size) and the shared
// confluence rubric (scoring version, star ratios, weights, the fibonacci epsilon). It is idempotent.
func applyOwnedScale(settings *Settings) {
	for i := range settings.Strategies {
		if !ownedMechanismStrategies[settings.Strategies[i].ID] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+10)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["pip_size"] = settings.LegacyRead.PipSize
		params["round_step"] = settings.LegacyRead.RoundStep
		params["confluence_scoring_version"] = settings.Confluence.ScoringVersion
		params["confluence_star_three_ratio"] = settings.Confluence.StarThreeRatio
		params["confluence_star_two_ratio"] = settings.Confluence.StarTwoRatio
		params["confluence_zone_quality_weight"] = settings.Confluence.ZoneQualityWeight
		params["confluence_mad_score_weight"] = settings.Confluence.MADScoreWeight
		params["fibonacci_confluence_weight"] = settings.Confluence.FibonacciWeight
		params["fibonacci_epsilon_atr"] = settings.Fib.EpsilonATR
		settings.Strategies[i].Parameters = params
	}
}

// applyLegacyDetector injects the shared frozen-detector thresholds, the
// instrument scale and the shared confluence/fibonacci contract into the
// detector-contract strategies' parameters. It is idempotent.
func applyLegacyDetector(settings *Settings) {
	for i := range settings.Strategies {
		if !legacyDetectorStrategies[string(settings.Strategies[i].ID)] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+len(settings.LegacyDetector)+10)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		for k, v := range settings.LegacyDetector {
			// RUN-1: a strategy that declares its own confluence_floor keeps it; every other strategy takes the shared detector floor, as before.
			if k == "confluence_floor" {
				if _, own := settings.Strategies[i].Parameters[k]; own {
					continue
				}
			}
			params[k] = v
		}
		params["pip_size"] = settings.LegacyRead.PipSize
		params["fvg_entry_max_width_price"] = settings.TechniqueZones.Technique.FVGEntryMaxWidthPrice
		params["confluence_scoring_version"] = settings.Confluence.ScoringVersion
		params["confluence_star_three_ratio"] = settings.Confluence.StarThreeRatio
		params["confluence_star_two_ratio"] = settings.Confluence.StarTwoRatio
		params["confluence_zone_quality_weight"] = settings.Confluence.ZoneQualityWeight
		params["confluence_mad_score_weight"] = settings.Confluence.MADScoreWeight
		params["fibonacci_confluence_weight"] = settings.Confluence.FibonacciWeight
		params["fibonacci_epsilon_atr"] = settings.Fib.EpsilonATR
		params["price_digits"] = float64(settings.Geometry.PriceDigits)
		params["technique_retest_max_touches"] = float64(settings.TechniqueZones.Technique.RetestMaxTouches)
		settings.Strategies[i].Parameters = params
	}
}

// applyCandleConfirmation gives every strategy analysis.require_candle_confirmation. A strategy reads it with strategyutil.RequireCandleConfirmation, which is
// true (the confirmation is required, as it has always been) when the key is absent. It is idempotent.
func applyCandleConfirmation(settings *Settings) {
	for i := range settings.Strategies {
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+1)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["require_candle_confirmation"] = settings.RequireCandleConfirmation
		settings.Strategies[i].Parameters = params
	}
}

// scalpBook are the shared M1-scalp stop/target leaves every strategy of the
// M5-setup / M1-confirmation lane reads (auto_algo.strategies.scalping.*).
var scalpBook = map[string]string{
	"buffer_m1_atr_multiple":         "auto_algo.strategies.scalping.stop.buffer_m1_atr_multiple",
	"buffer_minimum_spread_multiple": "auto_algo.strategies.scalping.stop.buffer_minimum_spread_multiple",
	"stop_minimum_pips":              "auto_algo.strategies.scalping.stop.minimum_pips",
	"stop_maximum_pips":              "auto_algo.strategies.scalping.stop.maximum_pips",
	"minimum_net_target_pips":        "auto_algo.strategies.scalping.target.minimum_net_target_pips",
	"maximum_spread_pips":            "auto_algo.strategies.scalping.policy.maximum_spread_pips",
}

// scalpLaneExtras are the leaves only one strategy of the lane reads.
var scalpLaneExtras = map[string]map[string]string{
	"impulse_pullback": {
		"buy_maximum_position":  "auto_algo.strategies.scalping.location.pullback_buy_maximum_position",
		"sell_minimum_position": "auto_algo.strategies.scalping.location.pullback_sell_minimum_position",
	},
	// PR-S4: Range Scalp and Impulse Retrace read the shared scalp book and nothing else from the lane.
	"range_scalp":     {},
	"impulse_retrace": {},
}

// scalpRoomStrategies read the opposing-barrier policy their room is measured with (SQ-1): the execution-zone width limits and the barrier buffer, the same
// leaves the Algo Bot's execution-time target-room check reads, so one set of walls is judged in both places.
var scalpRoomStrategies = map[string]bool{"range_scalp": true, "impulse_retrace": true}

func instrumentBarrierBuffer(doc *config.Document, symbol string) (any, bool, error) {
	if symbol == "" {
		return nil, false, nil
	}
	return doc.InstrumentOverride(symbol, "auto_algo", "actionability", "target_room", "barrier_buffer_atr")
}

// qualityBarrierStrategies are the strategies whose quality room is limited by the nearest valid opposing barrier (SQ-2). Range Scalp and Impulse Retrace read the
// same policy for their eligibility (applyScalpLane).
var qualityBarrierStrategies = map[string]bool{
	"supply": true, "demand": true, "order_block": true, "fvg": true, "flip_zone": true, "trendline": true, "break_retest": true,
	"confluence_zone": true, "round_number": true, "asia_range": true, "shock_retest": true,
}

// applyQualityBarrierPolicy gives the quality-room strategies the opposing-barrier policy the Algo Bot's target-room check reads: the execution-zone width limits
// and the instrument's barrier buffer. It changes no detector, entry, stop or target: a quality model reads it, nothing else. It is idempotent.
func applyQualityBarrierPolicy(settings *Settings, doc *config.Document, symbol string) error {
	widthATR, err := getFloat(doc, "execution.policy.execution_zone_max_width_atr")
	if err != nil {
		return err
	}
	widthPips, err := getFloat(doc, "execution.policy.execution_zone_max_width_pips")
	if err != nil {
		return err
	}
	buffer, err := barrierBufferATR(doc, symbol)
	if err != nil {
		return err
	}
	for i := range settings.Strategies {
		if !qualityBarrierStrategies[string(settings.Strategies[i].ID)] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+3)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["barrier_buffer_atr"], params["barrier_max_width_atr"], params["barrier_max_width_pips"] = buffer, widthATR, widthPips
		settings.Strategies[i].Parameters = params
	}
	return nil
}

// barrierBufferATR is the instrument's opposing-structure room buffer in ATR multiples: its own override
// (auto_algo.actionability.target_room.barrier_buffer_atr under the instrument or its pack) over the global leaf.
func barrierBufferATR(doc *config.Document, symbol string) (float64, error) {
	// Before a symbol is attached (LoadSettings) the global leaf stands in; ApplyInstrument applies the instrument's own.
	if raw, ok, err := instrumentBarrierBuffer(doc, symbol); err != nil {
		return 0, err
	} else if ok {
		switch v := raw.(type) {
		case float64:
			return v, nil
		case int:
			return float64(v), nil
		default:
			return 0, fmt.Errorf("instrument %s: barrier_buffer_atr must be a number, got %T", symbol, raw)
		}
	}
	return getFloat(doc, "auto_algo.actionability.target_room.barrier_buffer_atr")
}

// applyScalpLane gives the M5-setup / M1-confirmation scalp (Impulse Pullback) its instrument scale and the shared M1-scalp
// stop/target book (auto_algo.strategies.scalping.*), the same leaves the stop
// envelope and the execution policy read, so a setup is sized from one source.
// It is idempotent.
func applyScalpLane(settings *Settings, doc *config.Document, symbol string) error {
	for i := range settings.Strategies {
		extras, isScalp := scalpLaneExtras[string(settings.Strategies[i].ID)]
		if !isScalp {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+len(scalpBook)+len(extras)+2)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		for _, leaves := range []map[string]string{scalpBook, extras} {
			for key, path := range leaves {
				value, err := getFloat(doc, path)
				if err != nil {
					return err
				}
				params[key] = value
			}
		}
		pip, digits := settings.Geometry.PipSize, settings.Geometry.PriceDigits
		if pip <= 0 {
			// Before a symbol is attached the canonical defaults stand in.
			pip, digits = settings.LegacyRead.PipSize, 2
		}
		params["pip_size"] = pip
		params["price_digits"] = float64(digits)
		if scalpRoomStrategies[string(settings.Strategies[i].ID)] {
			for key, path := range map[string]string{
				"barrier_max_width_atr":  "execution.policy.execution_zone_max_width_atr",
				"barrier_max_width_pips": "execution.policy.execution_zone_max_width_pips",
			} {
				value, err := getFloat(doc, path)
				if err != nil {
					return err
				}
				params[key] = value
			}
			buffer, err := barrierBufferATR(doc, symbol)
			if err != nil {
				return err
			}
			params["barrier_buffer_atr"] = buffer
		}
		settings.Strategies[i].Parameters = params
	}
	return nil
}

// applyObserveOnly reads the instrument's observe-only strategy list and its
// observe-only structure timeframes.
func applyObserveOnly(settings *Settings, doc *config.Document, symbol string) error {
	settings.ObserveOnlyStructureTimeframes = nil
	rawTimeframes, hasTimeframes, err := doc.InstrumentOverride(symbol, "execution", "go_opportunity", "observe_only_structure_timeframes")
	if err != nil {
		return err
	}
	if hasTimeframes {
		items, isList := rawTimeframes.([]any)
		if !isList {
			return fmt.Errorf("instrument %s: observe_only_structure_timeframes must be a list, got %T", symbol, rawTimeframes)
		}
		settings.ObserveOnlyStructureTimeframes = make(map[market.Timeframe]bool, len(items))
		for _, item := range items {
			name, isString := item.(string)
			tf := market.Timeframe(name)
			if _, known := tf.Minutes(); !isString || !known {
				return fmt.Errorf("instrument %s: observe_only_structure_timeframes names unknown timeframe %v", symbol, item)
			}
			settings.ObserveOnlyStructureTimeframes[tf] = true
		}
	}
	raw, ok, err := doc.InstrumentOverride(symbol, "execution", "go_opportunity", "observe_only_strategies")
	if err != nil {
		return err
	}
	settings.ObserveOnly = nil
	if !ok {
		return nil
	}
	list, isList := raw.([]any)
	if !isList {
		return fmt.Errorf("instrument %s: observe_only_strategies must be a list, got %T", symbol, raw)
	}
	known := map[opportunity.StrategyID]bool{}
	for _, id := range strategy.KnownIDs() {
		known[id] = true
	}
	settings.ObserveOnly = make(map[opportunity.StrategyID]bool, len(list))
	for _, item := range list {
		name, isString := item.(string)
		if !isString || !known[opportunity.StrategyID(name)] {
			return fmt.Errorf("instrument %s: observe_only_strategies names unknown strategy %v", symbol, item)
		}
		settings.ObserveOnly[opportunity.StrategyID(name)] = true
	}
	return nil
}

// calibratedSpreadPips reads the instrument's calibrated median spread, in pips (PR-MATH1; algo-bot/scripts/noise_calibration.py). It is optional: absent is zero, and the
// spread floor of every noise threshold is then zero (the ATR term alone decides). A negative or non-numeric value is a configuration error.
func calibratedSpreadPips(doc *config.Document, symbol string) (float64, error) {
	raw, ok, err := doc.InstrumentValue(symbol, "price_scale", "calibrated_spread_pips")
	if err != nil || !ok {
		return 0, err
	}
	var v float64
	switch n := raw.(type) {
	case float64:
		v = n
	case int:
		v = float64(n)
	default:
		return 0, fmt.Errorf("instrument %s: calibrated_spread_pips must be a number, got %T", symbol, raw)
	}
	if v < 0 {
		return 0, fmt.Errorf("instrument %s: calibrated_spread_pips must not be negative", symbol)
	}
	return v, nil
}

// noiseThresholdStrategies read their thresholds as max(k x ATR, spread multiple x spread) (PR-MATH1) and so receive the instrument's calibrated spread in pips.
var noiseThresholdStrategies = map[strategy.StrategyID]bool{
	"confluence_zone": true, "supply": true, "demand": true, "order_block": true, "fvg": true, "ifvg": true, "crt": true, "break_retest": true,
	"round_number": true, "asia_range": true, "shock_retest": true, "range_scalp": true, "impulse_retrace": true, "htf_swing": true,
}

// applyNoiseSpread injects the calibrated spread into the noise-threshold strategies. It is idempotent.
func applyNoiseSpread(settings *Settings) {
	for i := range settings.Strategies {
		if !noiseThresholdStrategies[settings.Strategies[i].ID] {
			continue
		}
		params := make(map[string]any, len(settings.Strategies[i].Parameters)+1)
		for k, v := range settings.Strategies[i].Parameters {
			params[k] = v
		}
		params["spread_pips"] = settings.InstrumentSpreadPips
		settings.Strategies[i].Parameters = params
	}
}
