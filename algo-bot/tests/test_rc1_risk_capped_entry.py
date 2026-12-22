"""RC-1 geometry as owned by PR-SL60 (17 Dec 2026): the Algo Bot's fixed execution stop of a standard XAU plan (exactly 60 pips from the shallow entry, always a full three-leg
ladder at 60 / 50 / 40 pips from the stop, the risk leg 15 pips from the stop) and the entry fit that serves it. RC-1 held the stop at 50 and CUT Go's zone to fit; SL60 keeps the
stop at structure's level and RECALCULATES the entry (cases a, b, c, d: see risk_capped_entry). Every assertion that pinned ``maximum_stop_pips: 50`` now pins ``fixed_stop_pips: 60``;
the ones that pinned the refusal of a wide zone (``risk_capped_entry_zone_unavailable``) now pin the recalculated ladder, because that refusal is exactly what the owner replaced.

Run from ``algo-bot``:  ``python -m unittest tests.test_rc1_risk_capped_entry``  (the case-by-case and expiry proofs are in ``tests.test_sl60_fixed_stop``).

Pure geometry cases pin ``risk_capped_entry`` (exact Decimal, BUY/SELL symmetry, rounding, the minimum width, the per-leg check). The planning cases run the REAL adapter,
execution policy and plan builder on a production-replayed XAU opportunity (the Trendline M5 BUY of tests/test_trendline_timeframes.py, its SELL mirror, the Key Level of
tests/test_scalp_stop_cap.py) with the entry band, invalidation and live quote replaced by the geometry under test.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import unittest
from decimal import Decimal

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import trade_plan_builder as builder  # noqa: E402
from app.autotrade.execution_policy import _instrument_context, evaluate_execution_policy  # noqa: E402
from app.autotrade import risk_capped_entry as rc  # noqa: E402
from app.autotrade.risk_capped_entry import (  # noqa: E402
  EntryRiskConfigError, EntryRiskSettings, adverse_slippage_headroom_ticks, parse_entry_risk, refine_entry_zone, validate_prices,
)
from app.autotrade.trade_plan import TradePlan, TradePlanError  # noqa: E402
from app.core.config import runtime_config  # noqa: E402
from tests.test_trendline_timeframes import ENVELOPES, PIP, match_for  # noqa: E402
from tests import q2b_support  # noqa: E402

D = Decimal
ENFORCE = EntryRiskSettings(mode="enforce")


def zone(direction, low, high, stop, *, settings=ENFORCE, **kwargs):
  return refine_entry_zone(direction=direction, low=low, high=high, invalidation=stop, pip_size="0.1", digits=2, settings=settings, **kwargs)


class GeometryTests(unittest.TestCase):
  def test_the_wide_buy_zone_is_recalculated_at_sixty_fifty_forty_above_the_stop(self):
    refined = zone("BUY", 4200, 4206, 4198)  # the zone's shallow edge is 80 pips from the stop
    self.assertTrue(refined.ok)
    self.assertEqual((refined.low, refined.high, refined.stop), (D("4202.00"), D("4204.00"), D("4198.00")))
    self.assertEqual((refined.original_max_risk_pips, refined.refined_max_risk_pips, refined.width_pips), (D("80"), D("60"), D("20")))
    self.assertEqual((refined.reason, refined.case), (rc.RISK_REFINED, rc.CASE_ENTRY_RECALCULATED))
    self.assertEqual(refined.entry_shift_beyond_zone_pips, D("20"), "Go's shallow edge 4206.00 against the new shallow leg 4204.00")
    self.assertEqual(refined.risk_reduction_pips, D("20"))

  def test_the_wide_sell_zone_is_the_exact_mirror(self):
    refined = zone("SELL", 4200, 4206, 4208)
    self.assertTrue(refined.ok)
    self.assertEqual((refined.low, refined.high, refined.stop), (D("4202.00"), D("4204.00"), D("4208.00")))
    self.assertEqual((refined.original_max_risk_pips, refined.refined_max_risk_pips, refined.width_pips), (D("80"), D("60"), D("20")))
    self.assertEqual(refined.case, rc.CASE_ENTRY_RECALCULATED)

  def test_buy_and_sell_are_exact_mirrors_for_every_original_risk(self):
    for risk in (50, 60, 70, 80, 150):
      with self.subTest(risk=risk):
        depth = D(risk - 20) / 10
        buy = zone("BUY", D("4220") - depth, D("4220"), D("4220") - D(risk) / 10)
        sell = zone("SELL", D("7600") - D("4220"), D("7600") - D("4220") + depth, D("7600") - D("4220") + D(risk) / 10)
        self.assertTrue(buy.ok and sell.ok, (buy.detail, sell.detail))
        self.assertEqual((7600 - buy.high, 7600 - buy.low, 7600 - buy.stop), (sell.low, sell.high, sell.stop))
        self.assertEqual((buy.case, buy.reason), (sell.case, sell.reason))
        self.assertEqual((buy.refined_max_risk_pips, sell.refined_max_risk_pips), (D(min(risk, 60)),) * 2)
        self.assertEqual((buy.original_max_risk_pips, sell.original_max_risk_pips), (D(risk), D(risk)))
        self.assertEqual(buy.width_pips, D(risk - 20) if risk <= 60 else D("20"))

  def test_a_zone_already_inside_the_fixed_stop_is_exactly_the_zone_ae_published(self):
    for risk in (40, 50, 59, 60):
      with self.subTest(risk=risk):
        refined = zone("BUY", 4200, D("4203.0"), D("4203.0") - D(risk) / 10)
        self.assertTrue(refined.ok, refined.detail)
        self.assertEqual((refined.reason, refined.case), (rc.RISK_UNCHANGED, rc.CASE_ZONE_WITHIN_STOP))
        self.assertFalse(refined.changed)
        self.assertEqual((refined.low, refined.high), (D("4200"), D("4203.0")))
        self.assertEqual(refined.entry_shift_beyond_zone_pips, D("0"), "case a never shifts the entry")

  def test_risk_of_70_80_and_150_pips_recalculates_the_entry_never_moves_the_stop(self):
    for risk in (70, 80, 150):
      with self.subTest(risk=risk):
        top = D("4260")
        refined = zone("BUY", top - D(risk - 20) / 10, top, top - D(risk) / 10)
        self.assertTrue(refined.ok, refined.detail)
        self.assertEqual(refined.stop, top - D(risk) / 10, "the structural stop never moves")
        self.assertEqual((refined.high, refined.low), (refined.stop + D("6"), refined.stop + D("4")))
        self.assertEqual(refined.refined_max_risk_pips, D("60"))

  def test_a_zone_wholly_beyond_the_fixed_stop_is_recalculated_not_refused(self):
    # RC-1 refused this (no part of the zone within 50 pips). The owner replaced the refusal: the ladder rests deeper than Go's zone, price must come further into the structure.
    refined = zone("BUY", 4200, 4206, D("4194.00"))  # 120 pips from the shallow edge, 60 from the far one
    self.assertTrue(refined.ok, refined.detail)
    self.assertEqual((refined.case, refined.reason, refined.high, refined.low), (rc.CASE_ENTRY_RECALCULATED, rc.RISK_REFINED, D("4200.00"), D("4198.00")))
    self.assertEqual(refined.entry_shift_beyond_zone_pips, D("60"))

  def test_a_noise_buffer_wider_than_the_fixed_stop_is_refused_with_the_numbers(self):
    refined = zone("BUY", 4200, 4206, D("4192.00"), level=4200)  # S to L is 80 pips: a 60-pip entry would sit at 4198.00, under the level
    self.assertFalse(refined.ok)
    self.assertEqual((refined.reason, refined.case), (rc.NOISE_EXCEEDS_FIXED_STOP, rc.CASE_NOISE_EXCEEDS))
    self.assertEqual((refined.noise_buffer_pips, refined.fixed_stop_pips, refined.level, refined.stop), (D("80"), D("60"), D("4200"), D("4192.00")))
    self.assertIn("80", refined.detail)
    mirror = zone("SELL", 4200, 4206, D("4214.00"), level=4206)
    self.assertEqual((mirror.ok, mirror.reason, mirror.noise_buffer_pips), (False, rc.NOISE_EXCEEDS_FIXED_STOP, D("80")))

  def test_a_buffer_of_exactly_the_fixed_stop_is_not_the_wrong_side_of_the_level(self):
    exact = zone("BUY", 4200, 4206, D("4194.00"), level=4200)  # S to L is exactly 60 pips: the shallow leg is the level itself
    self.assertTrue(exact.ok)
    self.assertEqual(exact.high, D("4200.00"))
    over = zone("BUY", 4200, 4206, D("4193.99"), level=4200)
    self.assertFalse(over.ok)

  def test_the_level_defaults_to_the_far_edge_of_the_zone(self):
    refused = zone("BUY", 4200, 4206, D("4192.00"))
    self.assertEqual((refused.reason, refused.level), (rc.NOISE_EXCEEDS_FIXED_STOP, D("4200")))
    self.assertEqual(zone("SELL", 4200, 4206, D("4214.00")).level, D("4206"))

  def test_the_recalculation_can_be_switched_off_by_allow_entry_beyond_zone(self):
    refused = zone("BUY", 4200, 4206, D("4198.00"), settings=EntryRiskSettings(mode="enforce", allow_entry_beyond_zone=False))
    self.assertEqual((refused.ok, refused.reason), (False, rc.RISK_ZONE_UNAVAILABLE))
    self.assertTrue(zone("BUY", 4200, D("4203"), D("4198.00"), settings=EntryRiskSettings(mode="enforce", allow_entry_beyond_zone=False)).ok, "case a needs no recalculation")

  def test_a_zone_thinner_than_a_configured_minimum_is_refused_never_stretched(self):
    # Go's own zone is what case a keeps (it ships at minimum 0 = off, the lever stays): 20 pips of zone against a 30-pip minimum
    strict = EntryRiskSettings(mode="enforce", minimum_entry_zone_width_pips=D("30"))
    refused = zone("BUY", 4203, 4205, D("4200.00"), settings=strict)
    self.assertEqual((refused.ok, refused.reason, refused.width_pips), (False, rc.RISK_BELOW_MINIMUM_WIDTH, D("20")))
    self.assertTrue(zone("BUY", 4203, 4205, D("4200.00")).ok)

  def test_exactly_sixty_pips_of_risk_is_inside_and_one_tick_over_is_recalculated(self):
    exact = zone("BUY", 4206, 4209, D("4203.00"))
    self.assertEqual((exact.case, exact.refined_max_risk_pips), (rc.CASE_ZONE_WITHIN_STOP, D("60")))
    over = zone("BUY", 4206, D("4209.01"), D("4203.00"))  # 60.1 pips from the stop
    self.assertEqual((over.case, over.high, over.low), (rc.CASE_ENTRY_RECALCULATED, D("4209.00"), D("4207.00")))

  def test_the_stop_rounds_away_from_price_never_toward_it(self):
    self.assertEqual(zone("BUY", 4200, 4206, D("4198.009")).stop, D("4198.00"))
    self.assertEqual(zone("BUY", 4200, 4206, D("4197.991")).stop, D("4197.99"))
    self.assertEqual(zone("SELL", 4200, 4206, D("4207.991")).stop, D("4208.00"))
    self.assertEqual(zone("SELL", 4200, 4206, D("4208.001")).stop, D("4208.01"))

  def test_the_recalculated_legs_round_so_a_rounding_can_never_exceed_the_fixed_stop(self):
    refined = zone("BUY", 4200.004, 4206.004, D("4197.991"))  # stop 4197.99: the shallow leg is exactly 6.00 above it
    self.assertEqual((refined.high, refined.low), (D("4203.99"), D("4201.99")))
    self.assertEqual(refined.refined_max_risk_pips, D("60"))
    refined = zone("SELL", 4200.004, 4206.004, D("4208.001"))  # stop 4208.01
    self.assertEqual((refined.low, refined.high), (D("4202.01"), D("4204.01")))
    refined = zone("SELL", 4203.004, 4206.004, D("4208.00"))  # already inside: exactly AE's zone, no rounding of it
    self.assertEqual((refined.reason, refined.low, refined.high), (rc.RISK_UNCHANGED, D("4203.004"), D("4206.004")))

  def test_the_fixed_stop_is_the_settings_value_whatever_goes_envelope_says(self):
    narrower = EntryRiskSettings(mode="enforce", fixed_stop_pips=D("40"), leg_offsets_pips=(D("40"), D("30"), D("20")), risk_leg_offset_pips=D("15"))
    refined = zone("BUY", 4200, 4206, D("4198.00"), settings=narrower)
    self.assertEqual((refined.case, refined.high, refined.low, refined.refined_max_risk_pips), (rc.CASE_ENTRY_RECALCULATED, D("4202.00"), D("4200.00"), D("40")))

  def test_the_invalidation_must_be_beyond_the_zone(self):
    for direction, stop in (("BUY", D("4200.00")), ("BUY", D("4201.00")), ("SELL", D("4206.00")), ("SELL", D("4205.00"))):
      with self.subTest(direction=direction, stop=stop):
        self.assertEqual(zone(direction, 4200, 4206, stop).reason, rc.RISK_ZONE_UNAVAILABLE)

  def test_a_single_price_is_checked_never_moved_or_rounded(self):
    refined = zone("BUY", D("4202.956"), D("4202.956"), D("4198.00"), single_price=True)
    self.assertTrue(refined.ok)
    self.assertEqual((refined.low, refined.high), (D("4202.956"), D("4202.956")))
    self.assertFalse(zone("BUY", D("4204.056"), D("4204.056"), D("4198.00"), single_price=True).ok, "a projected line price cannot be recalculated")

  def test_the_fixed_stop_is_judged_on_every_leg_never_on_the_average(self):
    validate_prices(direction="BUY", stop=4198, prices=[4204, 4203, 4202], pip_size="0.1", cap_pips=60)
    # average distance 40 pips, but the first leg is 60.1 away
    with self.assertRaises(ValueError):
      validate_prices(direction="BUY", stop=4198, prices=[4204.01, 4199, 4198.5], pip_size="0.1", cap_pips=60)
    for prices in ([4204, 4198], [4204, 4197], [4198.00]):
      with self.assertRaises(ValueError):
        validate_prices(direction="BUY", stop=4198, prices=prices, pip_size="0.1", cap_pips=60)
    validate_prices(direction="SELL", stop=4208, prices=[4202, 4203, 4204], pip_size="0.1", cap_pips=60)
    with self.assertRaises(ValueError):
      validate_prices(direction="SELL", stop=4208, prices=[4201.99, 4204], pip_size="0.1", cap_pips=60)

  def test_permitted_adverse_slippage_is_the_headroom_under_the_fixed_stop(self):
    def ticks(prices):
      return adverse_slippage_headroom_ticks(direction="BUY", stop=4198, prices=prices, pip_size="0.1", digits=2, cap_pips=60)
    self.assertEqual(ticks([4204.00, 4203.00]), 0, "planned at the fixed stop: no adverse movement at all")
    self.assertEqual(ticks([4203.50, 4202.50]), 50)
    self.assertEqual(ticks([4203.995]), 0)
    self.assertEqual(ticks([4204.50]), 0, "already beyond: never negative")


class ConfigurationTests(unittest.TestCase):
  def test_the_default_is_off_and_nothing_else_changes(self):
    self.assertFalse(parse_entry_risk(None).enforced)
    self.assertFalse(parse_entry_risk({"mode": "off", "fixed_stop_pips": 60}).enforced)

  def test_the_shipped_configuration_enforces_standard_xau_only(self):
    xau = rc.entry_risk_settings(_instrument_context("XAU", runtime_config))
    self.assertTrue(xau.enforced)
    self.assertEqual(
      (xau.fixed_stop_pips, xau.leg_offsets_pips, xau.risk_leg_offset_pips, xau.allow_entry_beyond_zone, xau.minimum_entry_zone_width_pips, xau.enforce_before_submission),
      (D("60"), (D("60"), D("50"), D("40")), D("15"), True, D("0"), True),
    )
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      with self.subTest(symbol=symbol):
        self.assertFalse(rc.entry_risk_settings(_instrument_context(symbol, runtime_config)).enforced)
    self.assertFalse(parse_entry_risk(runtime_config.execution.entry_risk).enforced, "the global default is off")

  def test_the_aes_discovery_envelope_is_untouched(self):
    cfg = _instrument_context("XAU", runtime_config)
    self.assertEqual((cfg.execution.reaction.stop_min_pips, cfg.execution.reaction.stop_max_pips), (50, 70))

  def test_maximum_stop_pips_is_gone_with_no_alias(self):
    with self.assertRaises(EntryRiskConfigError) as raised:
      parse_entry_risk({"mode": "enforce", "maximum_stop_pips": 50})
    self.assertIn("fixed_stop_pips", str(raised.exception))

  def test_invalid_settings_fail_loudly(self):
    bad = (
      {"mode": "shadow"}, {"mode": True}, {"fixed_stop_pips": 0}, {"fixed_stop_pips": "x"}, {"fixed_stop_pips": 60.5}, {"minimum_entry_zone_width_pips": -1}, {"allow_entry_beyond_zone": "yes"},
      {"preserve_structural_invalidation": False}, {"enforce_per_leg": False}, {"allow_entry_zone_expansion": True}, {"surprise": 1},
      # offsets: strictly decreasing, the first equal to fixed_stop_pips, the risk leg below the last
      {"leg_offsets_pips": [60, 60, 40]}, {"leg_offsets_pips": [60, 40, 50]}, {"leg_offsets_pips": [50, 40, 30]}, {"leg_offsets_pips": []}, {"leg_offsets_pips": "60,50,40"},
      {"leg_offsets_pips": [60, 50, 40], "risk_leg_offset_pips": 40}, {"leg_offsets_pips": [60, 50, 40], "risk_leg_offset_pips": 45}, {"risk_leg_offset_pips": 0},
    )
    for section in bad:
      with self.subTest(section=section):
        with self.assertRaises(EntryRiskConfigError):
          parse_entry_risk(section)

  def test_the_ladder_geometry_must_match_the_ladder_the_route_lays(self):
    settings = parse_entry_risk({"mode": "enforce"})
    rc.validate_entry_risk_geometry(settings, ladder_spacing_pips=10, risk_leg_pips=15)
    with self.assertRaises(EntryRiskConfigError):
      rc.validate_entry_risk_geometry(settings, ladder_spacing_pips=15, risk_leg_pips=15)
    with self.assertRaises(EntryRiskConfigError):
      rc.validate_entry_risk_geometry(settings, ladder_spacing_pips=10, risk_leg_pips=20)
    with self.assertRaises(EntryRiskConfigError):
      rc.validate_entry_risk_geometry(parse_entry_risk({"mode": "enforce", "leg_offsets_pips": [60, 50]}), ladder_spacing_pips=10)
    rc.validate_entry_risk_geometry(parse_entry_risk({"mode": "off", "leg_offsets_pips": [60, 50]}), ladder_spacing_pips=10)


def _kl_raw(direction, *, low, high, stop, reference, target):
  from tests.test_scalp_stop_cap import TEMPLATES

  raw = copy.deepcopy(TEMPLATES["kl"])
  payload = raw["payload"]
  payload["direction"] = direction
  payload["entry"] = {"low": low, "high": high}
  payload["invalidation"]["price"] = stop
  payload["targets"] = [{"price": {"price": target, "label": "nearest_opposing_liquidity"}}]
  payload["technical_context"]["reference_price"] = reference
  if direction == "SELL":
    payload["technical_context"]["candle_evidence"]["direction"] = "SELL"
    payload["technical_context"]["bias"] = {"direction": "BUY", "layer": "intermediate"}
    payload["technical_context"]["higher_timeframes"] = [{"timeframe": "H1", "direction": "BUY", "layer": "internal", "reference_time": 1793329200}]
  return raw


def kl_match(direction, *, low, high, stop, reference, target):
  from app.analysis_client.models import parse_analysis_event
  from app.autotrade import go_opportunity_policy as go

  raw = _kl_raw(direction, low=low, high=high, stop=stop, reference=reference, target=target)
  event = parse_analysis_event("analysis.opportunity.v1", json.dumps(raw))
  return go.build_strategy_match(event, profile=go.REVIEWED_SCOPES["key_level"], now=raw["payload"]["created_at"] + 30)




class PlanningTests(unittest.TestCase):
  """The real planner. A BUY zone 3890.00-3902.00 (120 pips wide) with the structural invalidation at 3888.00 is 140 pips from the proximal edge: AE's own 50-70 envelope would not
  have published it (it no longer refuses it on XAU), the Algo Bot recalculates the entry. Its ladder rests at 3894.00 / 3893.00 / 3892.00, exactly 60 / 50 / 40 pips above the
  stop, deeper than the 3902.00 shallow edge of Go's zone."""

  cfg = None

  @classmethod
  def setUpClass(cls):
    cls.cfg = _instrument_context("XAU", runtime_config)

  def match(self, direction="BUY", *, low=None, high=None, stop=None):
    if direction == "BUY":
      m = kl_match("BUY", low=low or 3890.0, high=high or 3902.0, stop=stop or 3888.0, reference=3901.0, target=3960.0)
    else:
      m = kl_match("SELL", low=low or 3918.0, high=high or 3930.0, stop=stop or 3932.0, reference=3919.0, target=3860.0)
    return m

  def build(self, match, quote, **kwargs):
    return builder.build_trade_plan_from_strategy_match(
      match, plan_id="plan", setup_id="setup", thesis_id="thesis", pip_size=PIP["XAU"], spot_price=quote, regime="trend", executable_quote=quote, cfg=self.cfg,
      max_volume=100_000_000, **kwargs,
    )

  def policy(self, match, quote):
    return evaluate_execution_policy(match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote)

  def risks(self, plan):
    sign = 1 if plan.analysis.direction == "BUY" else -1
    prices = [leg.price for leg in plan.entry.legs] or [plan.entry.order_price]
    if plan.entry.risk_leg is not None:
      prices.append(plan.entry.risk_leg.price)
    return [(price - plan.stop.price) * sign / PIP["XAU"] for price in prices]

  # -- BUY ------------------------------------------------------------------------------------------------------------------------------------------------------

  def test_a_wide_buy_zone_is_recalculated_and_planned_as_the_ladder(self):
    quote = 3905.0  # above the ladder: price has not come back yet, the ladder rests (never chased)
    plan = self.build(self.match("BUY"), quote)
    self.assertEqual(plan.stop.price, D("3888.00"), "the structural stop is exactly AE's invalidation")
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3894.00"), D("3893.00"), D("3892.00")])
    self.assertEqual(plan.entry.type, "limit_ladder")
    self.assertTrue(all(leg.order_type in (None, "limit") for leg in plan.entry.legs))
    self.assertEqual([leg.volume_ratio for leg in plan.entry.legs], [D("0.6"), D("0.2"), D("0.2")])
    self.assertEqual(self.risks(plan), [60, 50, 40, 15])
    self.assertEqual(plan.entry.max_stop_distance, D("6.0"))
    self.assertTrue(all(risk <= 60 for risk in self.risks(plan)))
    TradePlan.from_dict(plan.to_dict())

  def test_the_recalculated_policy_carries_the_diagnostics(self):
    measured = self.policy(self.match("BUY"), 3905.0).measured
    self.assertEqual(measured["risk_capped_entry_reason"], rc.RISK_WAITING_RETEST)
    self.assertEqual((measured["original_entry_zone_low"], measured["original_entry_zone_high"]), (3890.0, 3902.0))
    self.assertEqual((measured["refined_entry_zone_low"], measured["refined_entry_zone_high"]), (3892.0, 3894.0))
    self.assertEqual((measured["original_max_risk_pips"], measured["refined_max_risk_pips"], measured["risk_reduction_pips"]), (140.0, 60.0, 80.0))
    self.assertEqual((measured["structural_invalidation"], measured["refined_entry_zone_width_pips"]), (3888.0, 20.0))
    self.assertEqual(measured["risk_capped_leg_stop_pips"], [60.0, 50.0, 40.0])
    self.assertEqual(measured["planned_execution_route"], "zone_split")
    self.assertIn("target_room_before_refinement_pips", measured)
    # PR-SL60: the plan's measured fields
    self.assertEqual(
      (measured["sl60_case"], measured["structural_stop_price"], measured["level_price"], measured["noise_buffer_pips"], measured["entry_shift_beyond_zone_pips"], measured["fixed_stop_pips"]),
      ("b", 3888.0, 3890.0, 20.0, 80.0, 60.0),
    )
    self.assertEqual(measured["sl60_live_state"], "waiting")

  def test_a_quote_above_the_recalculated_ladder_is_not_chased(self):
    plan = self.build(self.match("BUY"), 3897.0)  # inside AE's zone, ABOVE the ladder: a market entry would be 90 pips from the stop
    self.assertEqual(plan.entry.type, "limit_ladder")
    self.assertTrue(all(leg.order_type in (None, "limit") for leg in plan.entry.legs))
    self.assertEqual(plan.entry.legs[0].price, D("3894.00"))

  def test_a_quote_inside_the_ladder_enters_at_market_and_every_leg_stays_inside_the_fixed_stop(self):
    plan = self.build(self.match("BUY"), 3892.5)
    self.assertEqual(plan.entry.type, "market_with_limit_scale")
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3892.50"), D("3891.50"), D("3890.50")])
    self.assertEqual([leg.order_type for leg in plan.entry.legs][0], "market")
    # case d, today's handling: the stop is exactly 60 pips from the market leg (AE's 3888.00 was 45 away: moved out 15 pips, never in), the ladder 60 / 50 / 40, the risk leg 15
    self.assertEqual(plan.stop.price, D("3886.50"))
    self.assertEqual(self.risks(plan), [60, 50, 40, 15])
    self.assertEqual(plan.entry.max_slippage_ticks, 0, "a market leg at exactly the fixed stop permits no adverse slippage")

  def test_a_leg_planned_at_the_fixed_stop_permits_no_adverse_slippage(self):
    plan = self.build(self.match("BUY"), 3894.0)  # market L1 at exactly 60 pips
    self.assertEqual(plan.entry.legs[0].order_type, "market")
    self.assertEqual(plan.entry.max_slippage_ticks, 0)
    self.assertEqual(plan.entry.max_stop_distance, D("6.0"))

  def test_a_quote_through_the_whole_ladder_is_refused(self):
    for quote in (3891.0, 3889.0):
      with self.subTest(quote=quote):
        with self.assertRaises(builder.TradePlanBuildRejected) as refused:
          self.build(self.match("BUY"), quote)
        self.assertEqual(refused.exception.reason_code, rc.RISK_LADDER_UNAVAILABLE)
        self.assertEqual(refused.exception.measured["risk_capped_entry_reason"], rc.RISK_LADDER_UNAVAILABLE)

  def test_a_ladder_that_cannot_stay_above_the_stop_is_refused_never_completed_with_a_bad_leg(self):
    # zone 3890-3893 with the stop 1.30 under it: the quote at 3890.50 gives L3 3888.50, under the stop 3888.70
    match = self.match("BUY", low=3890.0, high=3893.0, stop=3888.7)
    with self.assertRaises(builder.TradePlanBuildRejected) as refused:
      self.build(match, 3890.5)
    self.assertEqual(refused.exception.reason_code, rc.RISK_LADDER_UNAVAILABLE)
    self.assertEqual(refused.exception.measured["stop_reject_detail"], "risk_capped_leg_beyond_stop")

  def test_a_zone_that_is_only_twenty_pips_deep_after_the_recalculation_is_still_a_full_ladder(self):
    # the recalculated ladder is three legs one price step apart from the shallow leg, the risk leg 15 pips from the stop, whatever width Go's zone had
    plan = self.build(self.match("BUY", low=3890.0, high=3902.0, stop=3887.0), 3905.0)
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3893.00"), D("3892.00"), D("3891.00")])
    self.assertEqual(plan.stop.price, D("3887.00"))
    self.assertEqual(self.risks(plan), [60, 50, 40, 15])
    self.assertEqual(self.policy(self.match("BUY", low=3890.0, high=3902.0, stop=3887.0), 3905.0).measured["refined_entry_zone_width_pips"], 20.0)

  def test_a_structural_stop_nearer_than_the_fixed_stop_is_moved_out_to_it_never_in(self):
    match = self.match("BUY", low=3893.5, high=3896.5, stop=3892.5)  # 40 pips from the proximal edge: inside the fixed stop, nothing to recalculate (case a)
    plan = self.build(match, 3910.0)
    self.assertEqual(plan.stop.price, D("3890.50"), "exactly 60 pips from the shallow entry 3896.50: AE's invalidation 3892.50 is 2.00 inside it")
    self.assertLess(plan.stop.price, D("3892.50"), "never tightened")
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3896.50"), D("3895.50"), D("3894.50")])
    self.assertEqual(self.risks(plan), [60, 50, 40, 15], "the full ladder and the risk leg 15 pips from the stop always fit")
    measured = self.policy(match, 3910.0).measured
    self.assertEqual((measured["sl60_case"], measured["entry_shift_beyond_zone_pips"]), ("a", 0.0))

  def test_card_price_snapping_never_runs_on_a_fixed_stop_plan(self):
    match = self.match("BUY", low=3890.0, high=3902.0, stop=3888.37)
    plan = self.build(match, 3892.61)
    self.assertEqual(plan.entry.legs[0].price, D("3892.61"), "the order price is the exact price, not the whole number the card used to print")
    self.assertEqual(plan.stop.price, D("3886.61"), "exactly 60 pips from the market leg, as the exact price")
    self.assertTrue(all(risk <= 60 for risk in self.risks(plan)))

  def test_an_approved_measurement_older_than_the_fixed_stop_is_judged_again(self):
    plan = self.build(self.match("BUY"), 3905.0)
    stale = dict(self.policy(self.match("BUY"), 3905.0).measured)
    stale["planned_leg_entry_prices"] = [3895.0, 3894.0, 3893.0]  # 70 pips from the stop: measured before the fixed stop existed
    stale["planned_entry_price"] = 3895.0
    stale["planned_entry_zone_high"] = 3895.0
    with self.assertRaises(builder.TradePlanBuildRejected) as refused:
      self.build(self.match("BUY"), 3905.0, approved_measured=stale)
    self.assertEqual(refused.exception.reason_code, rc.RISK_CAP_EXCEEDED)
    self.assertEqual(refused.exception.measured["stop_reject_detail"], "risk_capped_final_plan_over_ceiling")
    self.assertIsNotNone(plan)

  def test_a_volume_collapsed_ladder_still_holds_the_fixed_stop(self):
    plan = self.build(self.match("BUY"), 3892.5, account_equity=200.0)
    self.assertTrue(all(risk <= 60 for risk in self.risks(plan)))
    self.assertTrue(plan.entry.legs)

  def test_the_risk_leg_is_always_kept_exactly_15_pips_from_the_stop(self):
    # AE zones are at least 30 pips wide, so the nearest an invalidation can be to the proximal edge is a little over 30 pips; zone = 30 pips ending at the stated risk.
    for direction in ("BUY", "SELL"):
      for risk_pips in (31, 35, 40, 45, 50, 60, 70, 80):
        with self.subTest(direction=direction, ae_risk_pips=risk_pips):
          stop = D("3880.00")
          if direction == "BUY":
            high = stop + D(risk_pips) / 10
            plan = self.build(self.match("BUY", low=float(high - 3), high=float(high), stop=float(stop)), float(high) + 8)
            ae_stop_ok = plan.stop.price <= stop
          else:
            stop = D("3950.00")
            low = stop - D(risk_pips) / 10
            plan = self.build(self.match("SELL", low=float(low), high=float(low + 3), stop=float(stop)), float(low) - 8)
            ae_stop_ok = plan.stop.price >= stop
          self.assertTrue(ae_stop_ok, "the stop is never tightened")
          self.assertIsNotNone(plan.entry.risk_leg, "the risk leg is never dropped")
          sign = 1 if direction == "BUY" else -1
          self.assertEqual((plan.entry.risk_leg.price - plan.stop.price) * sign / PIP["XAU"], 15)
          self.assertEqual(len(plan.entry.legs), 3, "always the full ladder")
          self.assertEqual([leg.volume_ratio for leg in plan.entry.legs], [D("0.6"), D("0.2"), D("0.2")])
          self.assertEqual(self.risks(plan), [60, 50, 40, 15], "stop 60 pips from the shallow entry, legs a price step apart, risk leg 15 pips from the stop")

  def test_a_zone_beyond_what_the_noise_buffer_allows_is_refused_never_entered_beyond_the_level(self):
    # a 30-pip zone whose NEAR edge is 81 pips from the stop: the far edge (the level) is 51 pips away, a 60-pip entry still sits above it: planned deeper than Go's zone.
    high = D("3880.00") + D(81) / 10
    plan = self.build(self.match("BUY", low=float(high - 3), high=float(high), stop=3880.0), float(high) + 8)
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3886.00"), D("3885.00"), D("3884.00")])
    # near edge 100 or 140 pips away: the level alone is 70 / 110 pips from the stop, a 60-pip entry would sit under it
    for risk_pips in (100, 140):
      with self.subTest(ae_risk_pips=risk_pips):
        high = D("3880.00") + D(risk_pips) / 10
        with self.assertRaises(builder.TradePlanBuildRejected) as refused:
          self.build(self.match("BUY", low=float(high - 3), high=float(high), stop=3880.0), float(high) + 8)
        self.assertEqual(refused.exception.reason_code, rc.NOISE_EXCEEDS_FIXED_STOP)
        self.assertEqual(refused.exception.measured["sl60_case"], "c")
        self.assertEqual(refused.exception.measured["fixed_stop_pips"], 60.0)
        self.assertGreater(refused.exception.measured["noise_buffer_pips"], 60.0)

  def test_the_plan_contract_refuses_a_price_past_its_declared_ceiling(self):
    data = self.build(self.match("BUY"), 3905.0).to_dict()
    data["entry"]["legs"][0]["price"] = "3894.01"
    with self.assertRaises(TradePlanError):
      TradePlan.from_dict(data)
    data["entry"]["legs"][0]["price"] = "3894.00"
    data["entry"]["max_stop_distance"] = "0"
    with self.assertRaises(TradePlanError):
      TradePlan.from_dict(data)

  def test_the_opportunity_lifecycle_belongs_to_ae(self):
    match = self.match("BUY")
    plan = self.build(match, 3905.0)
    self.assertLessEqual(plan.expires_at, match.expires_at, "recalculating the entry never extends the opportunity")

  # -- SELL -----------------------------------------------------------------------------------------------------------------------------------------------------

  def test_a_wide_sell_zone_mirrors_the_buy_plan(self):
    plan = self.build(self.match("SELL"), 3905.0)  # zone 3918-3930, stop 3932: the ladder rests at 3926 / 3927 / 3928
    self.assertEqual(plan.stop.price, D("3932.00"))
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3926.00"), D("3927.00"), D("3928.00")])
    self.assertEqual(self.risks(plan), [60, 50, 40, 15])
    self.assertEqual(plan.entry.max_stop_distance, D("6.0"))

  def test_a_sell_quote_inside_the_ladder_enters_at_market(self):
    plan = self.build(self.match("SELL"), 3927.0)
    self.assertEqual(plan.entry.legs[0].order_type, "market")
    self.assertEqual([leg.price for leg in plan.entry.legs], [D("3927.00"), D("3928.00"), D("3929.00")])
    self.assertTrue(all(risk <= 60 for risk in self.risks(plan)))

  def test_every_plan_across_a_sweep_of_quotes_stays_inside_the_fixed_stop(self):
    for direction, lo, hi in (("BUY", 3892.0, 3894.0), ("SELL", 3926.0, 3928.0)):  # the recalculated ladders
      for quote in [3880.0 + step * 0.5 for step in range(0, 110)]:
        match = self.match(direction)
        try:
          plan = self.build(match, quote)
        except builder.TradePlanBuildRejected as refused:
          # the only refusal across the sweep is a quote through the ladder (nothing left to ladder into): never a plan past the fixed stop
          self.assertEqual(refused.reason_code, rc.RISK_LADDER_UNAVAILABLE, quote)
          self.assertTrue(quote <= lo if direction == "BUY" else quote >= hi, quote)
          continue
        with self.subTest(direction=direction, quote=quote):
          self.assertTrue(all(risk <= 60 for risk in self.risks(plan)), self.risks(plan))
          self.assertTrue(all(risk > 0 for risk in self.risks(plan)))

  # -- what is not SL60's ---------------------------------------------------------------------------------------------------------------------------------------

  def test_the_scalp_keeps_its_own_forty_pip_cap_and_no_ceiling_declaration(self):
    from tests.test_scalp_stop_cap import build as build_scalp, scalp_match

    match, spot, _worst = scalp_match("BUY", 35)
    plan = build_scalp(match, spot)
    self.assertIsNone(plan.entry.max_stop_distance)
    with self.assertRaises(builder.TradePlanBuildRejected) as refused:
      build_scalp(*(lambda m, s, w: (m, s))(*scalp_match("BUY", 45)))
    self.assertEqual(refused.exception.reason_code, "stop_exceeds_go_invalidation_envelope")

  def test_fx_declares_no_ceiling(self):
    self.assertFalse(rc.entry_risk_settings(_instrument_context("EURUSD", runtime_config)).enforced)


class CardTests(unittest.TestCase):
  def test_the_xau_card_prints_the_exact_refined_prices_and_keeps_whole_prices_whole(self):
    from app.autotrade.trade_card import format_entry_line, format_price, format_sl_line

    self.assertEqual(format_price(3893.0, "XAU"), "3,893")
    self.assertEqual(format_price(3892.61, "XAU"), "3,892.61")
    self.assertEqual(format_price(3888.37, "XAU"), "3,888.37")
    self.assertEqual(format_price(1.10005, "EURUSD", digits=5), "1.10005")
    self.assertIn("3,890 - 3,892.50", format_entry_line("XAU", 3890.0, 3892.5))
    self.assertIn("3,888.37", format_sl_line("XAU", 3888.37, 3892.61, pip_size=0.1))
    self.assertIn("risk <b>42 pips</b>", format_sl_line("XAU", 3888.37, 3892.61, pip_size=0.1))

  def test_turning_the_ceiling_off_restores_the_whole_number_card(self):
    from unittest import mock

    from app.autotrade import trade_card

    with mock.patch.object(trade_card, "xau_exact_prices", return_value=False):
      self.assertEqual(trade_card.format_price(3892.61, "XAU"), "3,893")


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
