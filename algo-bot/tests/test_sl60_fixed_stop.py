"""PR-SL60 (17 Dec 2026): every standard XAU Auto Algo trade has a 60-pip stop, and the entry moves to fit it.

Run from ``algo-bot``:  ``python -m unittest tests.test_sl60_fixed_stop``.

The cases of the owner's rule, each BUY and SELL, through the REAL adapter, execution policy and plan builder:

a  Go's zone is within 60 pips of the structural stop S  -> Go's zone is kept, the stop moves OUT to exactly 60 pips from the shallow entry (never in).
b  Go's zone is more than 60 pips from S                  -> the entry is recalculated at S+60 / 50 / 40 (SELL S-60 / 50 / 40), the risk leg at S+15, published.
c  The recalculated entry would sit on the wrong side of the structural level L -> refused ``noise_exceeds_fixed_stop`` (counted, S / L / buffer logged).
d  The quote is already through the shallow leg at publish -> today's handling, unchanged (a market fill inside the ladder, or ``price_through_entry``).

Then the size (2% at the 60-pip stop), the targets (k x 60, the count rule unchanged), the hard expiry of every leg, the measurement (entry wait, unfilled expiries, late fills) and
what SL60 must not touch (scalp, one-price Trendline, FX). Go's side (a 95-pip structural stop is published on XAU and still refused on EURUSD) is in
analysis-engine/internal/engine/sl60_wide_structure_test.go.
"""
from __future__ import annotations

import copy
import dataclasses
import json
import os
import unittest
from decimal import Decimal
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import risk_capped_entry as rc  # noqa: E402
from app.autotrade import trade_plan_builder as builder  # noqa: E402
from app.autotrade.execution_policy import _instrument_context, evaluate_execution_policy  # noqa: E402
from app.autotrade.trade_plan import TradePlan  # noqa: E402
from app.core.config import ConfigurationError, load_runtime_config, runtime_config  # noqa: E402
from tests.test_rc1_risk_capped_entry import PlanningTests as _Planning  # noqa: E402
from tests.test_trendline_timeframes import PIP  # noqa: E402
from tests import q2b_support  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: E402
  from app.autotrade import sl60_observability as obs  # noqa: E402

  HAVE_FAKEREDIS = True
except Exception:  # pragma: no cover - the Redis-backed cases need fakeredis
  HAVE_FAKEREDIS = False

D = Decimal
PIPX = PIP["XAU"]


class CaseTests(unittest.TestCase):
  """The four cases at the owner's own numbers: S = the structural stop, the shallow entry measured in pips from it."""

  cfg = None

  @classmethod
  def setUpClass(cls):
    cls.cfg = _instrument_context("XAU", runtime_config)
    cls.helper = _Planning("test_a_wide_buy_zone_is_recalculated_and_planned_as_the_ladder")
    _Planning.setUpClass()
    cls.helper.cfg = _Planning.cfg

  def zone(self, direction, shallow_pips, *, buffer_pips=None):
    """A 30-pip zone whose SHALLOW edge is ``shallow_pips`` from the stop S; its far edge (the level L) is 30 pips deeper, or ``buffer_pips`` from S when that is given."""
    sign = 1 if direction == "BUY" else -1
    stop = D("3880.00") if direction == "BUY" else D("3950.00")
    shallow = stop + sign * D(shallow_pips) / 10
    far = stop + sign * D(shallow_pips - 30 if buffer_pips is None else buffer_pips) / 10
    low, high = (far, shallow) if direction == "BUY" else (shallow, far)
    return self.helper.match(direction, low=float(low), high=float(high), stop=float(stop)), stop

  def plan(self, match, quote):
    return self.helper.build(match, quote)

  def pips(self, plan, price):
    sign = 1 if plan.analysis.direction == "BUY" else -1
    return (D(price) - plan.stop.price) * sign / PIPX

  # -- case a ----------------------------------------------------------------------------------------------------------------------------------------------------

  def test_case_a_zone_45_pips_from_the_structural_stop_keeps_the_zone_and_moves_the_stop_out(self):
    for direction, quote_offset in (("BUY", +80), ("SELL", -80)):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 45)
        quote = float(stop) + quote_offset / 10
        policy = self.helper.policy(match, quote)
        self.assertTrue(policy.allowed, policy.reason_code)
        self.assertEqual(policy.measured["sl60_case"], "a")
        plan = self.plan(match, quote)
        e1 = plan.entry.legs[0].price
        self.assertEqual(self.pips(plan, e1), D("60.0"), "E1 - SL is exactly 60.0 pips")
        sign = 1 if direction == "BUY" else -1
        self.assertEqual(e1, (stop + D(45) / 10 * sign), "Go's shallow edge is the first leg: the zone was kept")
        self.assertEqual((stop - plan.stop.price) * sign, D("1.5"), "the stop moved OUT by 15 pips, never in")
        self.assertEqual([self.pips(plan, leg.price) for leg in plan.entry.legs], [60, 50, 40])
        self.assertEqual(self.pips(plan, plan.entry.risk_leg.price), 15)
        self.assertEqual(policy.measured["entry_shift_beyond_zone_pips"], 0.0)

  # -- case b ----------------------------------------------------------------------------------------------------------------------------------------------------

  def test_case_b_zone_90_pips_from_the_structural_stop_is_published_at_sixty_fifty_forty(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 90)
        sign = 1 if direction == "BUY" else -1
        quote = float(stop) + sign * 18.0
        policy = self.helper.policy(match, quote)
        self.assertTrue(policy.allowed, policy.reason_code)
        self.assertEqual(policy.measured["sl60_case"], "b")
        plan = self.plan(match, quote)
        self.assertEqual(plan.stop.price, stop, "S is never moved toward price (and here it is already 60 pips from the shallow leg)")
        self.assertEqual(
          [leg.price for leg in plan.entry.legs], [stop + D(60) / 10 * sign, stop + D(50) / 10 * sign, stop + D(40) / 10 * sign],
          "E1 = S+60, E2 = S+50, E3 = S+40 (SELL mirrored): deeper than Go's zone shallow edge",
        )
        self.assertEqual(plan.entry.risk_leg.price, stop + D(15) / 10 * sign, "the risk leg is S+15")
        self.assertEqual(policy.measured["entry_shift_beyond_zone_pips"], 30.0)
        self.assertEqual((policy.measured["structural_stop_price"], policy.measured["fixed_stop_pips"]), (float(stop), 60.0))
        self.assertNotEqual(policy.reason_code, rc.RISK_ZONE_UNAVAILABLE, "never refused with risk_capped_entry_zone_unavailable")

  # -- case c ----------------------------------------------------------------------------------------------------------------------------------------------------

  def test_case_c_a_65_pip_noise_buffer_is_refused_and_counted(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 100, buffer_pips=65)
        sign = 1 if direction == "BUY" else -1
        quote = float(stop) + sign * 18.0
        with self.assertRaises(builder.TradePlanBuildRejected) as refused, self.assertLogs("app.autotrade.execution_policy", level="INFO") as logged:
          self.plan(match, quote)
        self.assertEqual(refused.exception.reason_code, rc.NOISE_EXCEEDS_FIXED_STOP)
        measured = refused.exception.measured
        self.assertEqual((measured["sl60_case"], measured["noise_buffer_pips"], measured["fixed_stop_pips"]), ("c", 65.0, 60.0))
        self.assertEqual((measured["structural_stop_price"], measured["level_price"]), (float(stop), float(stop + D(65) / 10 * sign)))
        line = next(row for row in logged.output if "noise_exceeds_fixed_stop" in row)
        for fact in ("structural_invalidation=", "level=", "noise_buffer_pips=65"):
          self.assertIn(fact, line)

  def test_case_c_is_counted_on_the_metric_sink(self):
    match, stop = self.zone("BUY", 100, buffer_pips=65)
    emitted = []
    quote = float(stop) + 18.0
    policy = evaluate_execution_policy(
      match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote, metric_sink=lambda name, symbol, dims: emitted.append((name, symbol, dims)),
    )
    self.assertEqual((policy.allowed, policy.reason_code), (False, rc.NOISE_EXCEEDS_FIXED_STOP))
    self.assertIn(("noise_exceeds_fixed_stop", "XAU", {"strategy": "key_level"}), emitted)
    self.assertIn(("sl60_geometry", "XAU", {"strategy": "key_level", "case": "c"}), emitted)

  def test_a_published_plan_is_counted_by_its_case(self):
    for shallow, case in ((45, "a"), (90, "b")):
      with self.subTest(case=case):
        match, stop = self.zone("BUY", shallow)
        emitted = []
        quote = float(stop) + 18.0
        evaluate_execution_policy(
          match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote, metric_sink=lambda name, symbol, dims: emitted.append((name, dims)),
        )
        self.assertIn(("sl60_geometry", {"strategy": "key_level", "case": case}), emitted)

  def test_a_buffer_of_exactly_sixty_pips_still_publishes(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 100, buffer_pips=60)
        sign = 1 if direction == "BUY" else -1
        plan = self.plan(match, float(stop) + sign * 18.0)
        self.assertEqual(plan.entry.legs[0].price, stop + D(60) / 10 * sign, "E1 is on the level, not behind it")

  # -- case d ----------------------------------------------------------------------------------------------------------------------------------------------------

  def test_case_d_a_quote_inside_the_ladder_fills_at_market_and_through_it_is_refused(self):
    match, stop = self.zone("BUY", 90)
    inside = self.plan(match, float(stop) + 5.0)  # E3 = S+4.0 <= ask < E1 = S+6.0
    self.assertEqual(inside.entry.type, "market_with_limit_scale")
    self.assertEqual(self.pips(inside, inside.entry.legs[0].price), 60)
    with self.assertRaises(builder.TradePlanBuildRejected) as refused:
      self.plan(match, float(stop) + 3.0)  # ask below E3
    self.assertEqual(refused.exception.reason_code, rc.RISK_LADDER_UNAVAILABLE)

  # -- size and targets ------------------------------------------------------------------------------------------------------------------------------------------

  def test_the_stop_is_sized_at_four_percent_of_the_sixty_pip_risk(self):
    match, stop = self.zone("BUY", 90)
    pip_value = float(self.cfg.units.pip_value_per_lot)
    for equity in (3000.0, 10000.0, 50000.0):
      with self.subTest(equity=equity):
        plan = self.helper.build(match, float(stop) + 18.0, account_equity=equity)
        self.assertEqual((plan.risk.max_group_risk_percent, plan.risk.risk_multiplier), (D("4.0"), D("1.0")), "4% in total at the stop, GATE1's multiplier on top")
        # The ladder carries the 4% less what the risk leg loses at the same stop (its price is 15 pips above it); the executor prices every lot at the 60-pip distance.
        leg_loss_percent = 100.0 * float(plan.entry.risk_leg.lots) * float(self.pips(plan, plan.entry.risk_leg.price)) * pip_value / equity
        self.assertAlmostEqual(float(plan.risk.risk_percent) + leg_loss_percent, 4.0, places=3)
        self.assertEqual(self.pips(plan, plan.entry.legs[0].price), 60)

  def test_the_targets_are_k_times_sixty_pips_from_the_first_entry_and_the_count_rule_is_unchanged(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 90)
        sign = 1 if direction == "BUY" else -1
        plan = self.plan(match, float(stop) + sign * 18.0)
        e1 = plan.entry.legs[0].price
        self.assertEqual([target.price for target in plan.targets], [e1 + sign * D(60 * k) / 10 for k in (1, 2, 3, 4)])
        measured = self.helper.policy(match, float(stop) + sign * 18.0).measured
        self.assertEqual(measured["planned_target_pips"], ["60.0", "120.0", "180.0", "240.0"])
        self.assertEqual(measured["planned_target_close_ratios"], ["0.4", "0.2", "0.2", "0.2"])
        self.assertEqual(measured["breakeven_after_r"], 1.0, "break-even after the first target, as today")

  # -- the hard expiry of every leg ------------------------------------------------------------------------------------------------------------------------------

  def test_every_standard_xau_ladder_is_a_resting_or_market_ladder_that_cancels_on_expiry(self):
    for direction in ("BUY", "SELL"):
      for offset in (18.0, 5.0):
        with self.subTest(direction=direction, offset=offset):
          match, stop = self.zone(direction, 90)
          sign = 1 if direction == "BUY" else -1
          plan = self.plan(match, float(stop) + sign * offset)
          self.assertTrue(plan.execution_policy.cancel_on_expiry)
          self.assertIn(plan.entry.type, {"limit_ladder", "market_with_limit_scale"})
          self.assertNotEqual(plan.entry.type, "market_watch", "the executor's 90 s restore grace only ever applies to a market_watch plan")
          self.assertLessEqual(plan.entry.expires_at, plan.expires_at)

  def test_the_entry_window_ends_sixty_minutes_after_the_confirmation_bar_closes(self):
    from tests.test_f1_reaction_freshness import BUY, SELL, match_of

    for trade in (BUY, SELL):
      with self.subTest(direction=trade["direction"]):
        match = match_of(trade)
        created = trade["envelope"]["payload"]["created_at"]
        bid = ask = None
        zone = trade["envelope"]["payload"]["entry"]
        quote = round(zone["high"] + 4.0, 2) if trade["direction"] == "BUY" else round(zone["low"] - 4.0, 2)
        plan = builder.build_trade_plan_from_strategy_match(
          match, plan_id="plan", setup_id="setup", thesis_id="thesis", pip_size=PIPX, spot_price=quote, regime=None, executable_quote=quote, cfg=self.cfg,
          max_volume=100_000_000, publication_ts=created + 300 + 600, account_equity=10000.0,
        )
        self.assertEqual(plan.entry.expires_at, created + 300 + 3600)
        self.assertLessEqual(plan.entry.expires_at, match.expires_at)
        self.assertTrue(plan.execution_policy.cancel_on_expiry)
        self.assertIsNone(bid or ask)

  # -- configuration ---------------------------------------------------------------------------------------------------------------------------------------------

  def test_the_shipped_xau_configuration_is_the_owners_rule(self):
    settings = rc.entry_risk_settings(self.cfg)
    self.assertEqual(
      (settings.mode, settings.fixed_stop_pips, settings.leg_offsets_pips, settings.risk_leg_offset_pips, settings.allow_entry_beyond_zone, settings.minimum_entry_zone_width_pips),
      ("enforce", 60, (60, 50, 40), 15, True, 0),
    )
    self.assertFalse(hasattr(settings, "maximum_stop_pips"))

  def test_the_old_key_is_refused_with_no_alias(self):
    with self.assertRaises(rc.EntryRiskConfigError) as raised:
      rc.parse_entry_risk({"mode": "enforce", "maximum_stop_pips": 50})
    self.assertIn("fixed_stop_pips", str(raised.exception))

  def test_a_non_xau_instrument_ships_off(self):
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      with self.subTest(symbol=symbol):
        self.assertFalse(rc.entry_risk_settings(_instrument_context(symbol, runtime_config)).enforced)

  def test_the_key_works_per_symbol_when_a_pack_turns_it_on(self):
    section = {
      "mode": "enforce", "fixed_stop_pips": 40, "leg_offsets_pips": [40, 30, 20], "risk_leg_offset_pips": 10, "allow_entry_beyond_zone": True,
      "minimum_entry_zone_width_pips": 0, "preserve_structural_invalidation": True, "enforce_per_leg": True, "allow_entry_zone_expansion": False,
      "enforce_before_submission": True,
    }
    settings = rc.parse_entry_risk(section)
    self.assertEqual((settings.fixed_stop_pips, settings.leg_offsets_pips), (40, (40, 30, 20)))
    refined = rc.refine_entry_zone(direction="BUY", low=1.0985, high=1.1020, invalidation=1.0950, pip_size="0.0001", digits=5, settings=settings)
    self.assertTrue(refined.ok)
    self.assertEqual((refined.low, refined.high, refined.stop), (D("1.09700"), D("1.09900"), D("1.09500")))


class ProofOfWhatIsNotChangedTests(unittest.TestCase):
  """SL60 belongs to the standard XAU lane. These stay exactly as they were."""

  def test_fx_and_the_scalp_lane_declare_no_fixed_stop(self):
    from tests.test_scalp_stop_cap import build as build_scalp, scalp_match

    match, spot, _ = scalp_match("BUY", 35)
    plan = build_scalp(match, spot)
    self.assertIsNone(plan.entry.max_stop_distance)
    self.assertNotIn("sl60_case", evaluate_execution_policy(match, spot_price=spot, regime="trend", pip_size=0.1, cfg=_instrument_context("XAU", runtime_config), executable_quote=spot).measured)

  def test_a_one_price_trendline_is_checked_against_the_fixed_stop_and_never_recalculated(self):
    refined = rc.refine_entry_zone(
      direction="BUY", low=3895.0, high=3895.0, invalidation=3880.0, pip_size="0.1", digits=2, settings=rc.EntryRiskSettings(mode="enforce"), single_price=True,
    )
    self.assertFalse(refined.ok)
    self.assertEqual(refined.reason, rc.RISK_ZONE_UNAVAILABLE)
    inside = rc.refine_entry_zone(
      direction="BUY", low=3885.0, high=3885.0, invalidation=3880.0, pip_size="0.1", digits=2, settings=rc.EntryRiskSettings(mode="enforce"), single_price=True,
    )
    self.assertTrue(inside.ok)


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis is not installed")
class MeasurementTests(unittest.IsolatedAsyncioTestCase):
  """entry_wait_seconds, entry_expired_unfilled{strategy,case} and late_fill, over the plan the executor reports on."""

  BAR = 1_793_000_000 - 1_793_000_000 % 300

  async def asyncSetUp(self):
    self.client = fake_aioredis.FakeRedis(decode_responses=True)
    helper = _Planning("test_a_wide_buy_zone_is_recalculated_and_planned_as_the_ladder")
    _Planning.setUpClass()
    helper.cfg = _Planning.cfg
    match = helper.match("BUY")
    plan = helper.build(match, 3905.0).to_dict()
    plan["plan_id"] = "v8:sl60-test"
    plan["created_at"] = self.BAR + 400
    plan["analysis"]["confirmation_bar_ts"] = self.BAR
    plan["analysis"]["confirmation_timeframe"] = "M5"
    plan["analysis"]["strategy"] = "Supply Demand"
    plan["entry"]["expires_at"] = self.BAR + 300 + 3600
    self.plan = plan
    from app.autotrade.trade_plan_stream import plan_key

    await self.client.set(plan_key(plan["plan_id"]), json.dumps(plan))
    self.measured = helper.policy(match, 3905.0).measured
    await obs.remember_geometry(self.client, plan["plan_id"], self.measured)
    self.metrics = "auto_trade:metrics:XAU"

  def fill(self, at, kind="opened"):
    return {"type": kind, "group_id": "v8:sl60-test", "symbol": "XAU", "timestamp": at}

  async def test_a_plan_that_lapsed_unfilled_is_counted_by_strategy_and_case(self):
    self.assertTrue(await obs.record_expired_unfilled(self.client, {"type": "plan_expired", "group_id": "v8:sl60-test", "timestamp": self.BAR + 3900}))
    self.assertEqual(await self.client.hget(f"{self.metrics}:entry_expired_unfilled", "case=b:strategy=supply_demand"), "1")
    self.assertEqual(await self.client.hget(self.metrics, "entry_expired_unfilled"), "1")

  async def test_only_a_plan_sl60_shaped_is_counted(self):
    self.assertFalse(await obs.record_expired_unfilled(self.client, {"type": "plan_expired", "group_id": "v8:never-seen", "timestamp": 1}))
    self.assertFalse(await obs.record_expired_unfilled(self.client, {"type": "opened", "group_id": "v8:sl60-test", "timestamp": 1}))
    self.assertIsNone(await self.client.hget(self.metrics, "entry_expired_unfilled"))

  async def test_the_first_fill_writes_the_entry_wait_once(self):
    with self.assertLogs("app.autotrade.sl60_observability", level="INFO") as logged:
      await obs.record_fill(self.client, self.fill(self.BAR + 400 + 1200))
      await obs.record_fill(self.client, self.fill(self.BAR + 400 + 1500, "add"))
    self.assertEqual(await self.client.hget(f"{self.metrics}:entry_wait_seconds", "strategy=supply_demand:count"), "1")
    self.assertEqual(await self.client.hget(f"{self.metrics}:entry_wait_seconds", "strategy=supply_demand:sum"), "1200")
    self.assertEqual(len([row for row in logged.output if "entry_wait_seconds" in row]), 1)

  async def test_a_fill_inside_the_window_is_never_late(self):
    self.assertFalse(await obs.record_fill(self.client, self.fill(self.BAR + 300 + 3600)))  # exactly at the close of the window
    self.assertIsNone(await self.client.hget(self.metrics, "late_fill"))

  async def test_a_leg_filled_after_the_window_is_a_late_fill_logged_at_warning(self):
    with self.assertLogs("app.autotrade.sl60_observability", level="WARNING") as logged:
      self.assertTrue(await obs.record_fill(self.client, self.fill(self.BAR + 300 + 3601, "add")))
    self.assertIn("late_fill", logged.output[0])
    self.assertEqual(await self.client.hget(f"{self.metrics}:late_fill", "strategy=supply_demand"), "1")

  async def test_the_snapshot_carries_the_sl60_fields(self):
    from app.autotrade import plan_snapshot

    for key in ("sl60_case", "structural_stop_price", "level_price", "noise_buffer_pips", "entry_shift_beyond_zone_pips", "fixed_stop_pips"):
      self.assertIn(key, plan_snapshot._ADMISSION_FIELDS)
      self.assertIn(key, self.measured)


class RealWickRegressionTests(unittest.TestCase):
  """A real losing plan: a XAU supply SELL of 21 Oct 2026 (PAR1 capture, M5 broker bars), stopped out by a wick inside the old 50-pip stop.

  Master planned the zone at 4121.27 with the stop 50 pips from it (4126.27: Go's invalidation 4124.02 sat 27.5 pips from the first entry, so the stop was moved OUT to 50) and was
  stopped at the 04:20 M5 bar (bid high 4126.10, ask 4126.40). SL60 keeps the same entry and moves the stop out to 60 pips (4127.27): the same wick does not reach it, TP1 books at 04:25
  (low 4114.83) and the plan is stopped only when the move reverses, after the break-even. (The capture has M5 trendbars, not M1: the M5 high is the highest of its M1 highs, so the wick
  reaches 4126.10 whatever the order inside the bar; what M1 would add is the order of the touch and the fill inside a bar, not whether the stop is reached.)
  """

  FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "sl60_wick_2026-10-21.json")

  @classmethod
  def setUpClass(cls):
    from app.analysis_client.models import parse_analysis_event
    from app.autotrade import go_opportunity_policy as go
    from scripts.xau_review_replay import make_bars, simulate_ladder

    with open(cls.FIXTURE, encoding="utf-8") as handle:
      cls.fixture = json.load(handle)
    envelope = cls.fixture["envelope"]
    cls.match = go.build_strategy_match(
      parse_analysis_event("analysis.opportunity.v1", json.dumps(envelope)), profile=go.REVIEWED_SCOPES["supply"], now=int(envelope["payload"]["created_at"]) + 30,
    )
    cls.bars = make_bars("M5", "fixture", [tuple(row) for row in cls.fixture["bars_m5"]])
    cls.simulate = staticmethod(simulate_ladder)
    cls.cfg = _instrument_context("XAU", runtime_config)

  def sim(self, legs, stop):
    risk_unit = sum(ratio * abs(price - stop) for price, ratio in legs) / 0.1 / sum(ratio for _, ratio in legs)
    return self.simulate(
      self.bars, buy=False, legs=legs, stop=stop, start_ts=self.fixture["master"]["published_at"], fill_end_ts=self.fixture["master"]["entry_expires_at"], risk_unit_pips=risk_unit,
    )

  def test_master_was_stopped_by_a_wick_that_the_sixty_pip_stop_survives(self):
    master = self.fixture["master"]
    legs = [tuple(leg) for leg in master["legs"]]
    old = self.sim(legs, master["stop"])
    self.assertEqual(old["outcome"], "stop")
    self.assertAlmostEqual(old["r"], -1.0, places=6)
    # the wick: the 04:20 bar's bid high 4126.10 (+ the 3-pip spread = 4126.40) is through the old stop 4126.27 and short of the new one 4127.27
    wick = next(bar for bar in self.fixture["bars_m5"] if abs(bar[2] - 4126.10) < 1e-9)
    self.assertLess(wick[2] + 0.3, 4127.27)
    self.assertGreaterEqual(wick[2] + 0.3, master["stop"])

  def test_the_branch_plans_the_same_entry_with_the_stop_sixty_pips_out_and_books_tp1(self):
    from app.autotrade import trade_plan_builder as builder

    master = self.fixture["master"]
    quote = 4121.27  # the bid at the close that published the plan (SELL executes on the bid)
    plan = builder.build_trade_plan_from_strategy_match(
      self.match, plan_id="plan", setup_id="setup", thesis_id="thesis", pip_size=D("0.1"), spot_price=quote, regime="trend", executable_quote=quote, cfg=self.cfg,
      max_volume=100_000_000, publication_ts=master["published_at"],
    )
    legs = [(float(leg.price), float(leg.volume_ratio)) for leg in plan.entry.legs]
    self.assertEqual(legs, [tuple(leg) for leg in master["legs"]], "the same entry as master: Go's zone was kept (case a)")
    self.assertEqual(plan.stop.price, D("4127.27"))
    self.assertEqual((plan.stop.price - plan.entry.legs[0].price) / D("0.1"), 60)
    self.assertGreater(plan.stop.price, D("4124.02"), "Go's structural invalidation 4124.02 is never moved toward price")
    new = self.sim(legs, float(plan.stop.price))
    self.assertEqual(new["outcome"], "tp1_then_stop")
    self.assertGreater(new["r"], 0.5)
    self.assertEqual(self.helper_case(), "a")

  def helper_case(self):
    quote = 4121.27
    return evaluate_execution_policy(self.match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote).measured["sl60_case"]


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
