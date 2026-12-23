"""PR-SL60b (23 Dec 2026): SL60 case b no longer moves the ladder without limit.

Run from ``algo-bot``:  ``python -m unittest tests.test_sl60b_case_b_limits``.

Three keys of ``execution.entry_risk`` (the XAU pack): ``case_b_max_shift_pips`` (60) refuses ``case_b_shift_too_far`` when the recalculated first leg E1 lies farther than that from
Go's zone shallow edge, ``max_entry_distance_atr`` (1.5) refuses ``entry_too_far_from_price`` when E1 rests farther than that many ATRs behind the executable quote at publish, and
``forming_card_max_distance_atr`` (1) keeps the Telegram root card back until the order activates. These tests run on the SHIPPED configuration. The fixture is the one of
``tests.test_q2b_case_a``: a 30-pip zone whose shallow edge is ``shallow_pips`` from the structural stop S; E1 is S + 60 pips, so the shift is ``shallow_pips - 60``; the ATR is 3.0
(30 pips), so 1 ATR is 3.0 and 1.5 ATR is 4.5 in price.
"""
from __future__ import annotations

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
from app.core.config import runtime_config  # noqa: E402
from tests import test_scalp_stop_cap as scalp  # noqa: E402
from tests.test_rc1_risk_capped_entry import PlanningTests as _Planning  # noqa: E402

D = Decimal
STOP_BUY, STOP_SELL = D("3880.00"), D("3950.00")
E1_OFFSET = D("6.0")  # S + 60 pips


class _Fixture(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.cfg = _instrument_context("XAU", runtime_config)
    cls.helper = _Planning("test_a_wide_buy_zone_is_recalculated_and_planned_as_the_ladder")
    _Planning.setUpClass()
    cls.helper.cfg = _Planning.cfg

  def zone(self, direction, shallow_pips):
    sign = 1 if direction == "BUY" else -1
    stop = STOP_BUY if direction == "BUY" else STOP_SELL
    shallow = stop + sign * D(shallow_pips) / 10
    far = stop + sign * D(shallow_pips - 30) / 10
    low, high = (far, shallow) if direction == "BUY" else (shallow, far)
    match = self.helper.match(direction, low=float(low), high=float(high), stop=float(stop))
    # The structure's level L sits 50 pips from S whatever the zone is: E1 (S + 60) is then on the right side of it, so this is case b, never case c.
    level = float(stop + sign * D("5.0"))
    match = dataclasses.replace(match, **({"structure_low": level} if direction == "BUY" else {"structure_high": level}))
    return match, stop

  def quote_behind_e1(self, direction, atr_multiple):
    """A quote ``atr_multiple`` ATRs behind E1 (the price has to come back down to a BUY ladder, up to a SELL one)."""
    stop = STOP_BUY if direction == "BUY" else STOP_SELL
    sign = 1 if direction == "BUY" else -1
    return float(stop + sign * (E1_OFFSET + D(str(atr_multiple)) * 3))


class ConfigurationTests(unittest.TestCase):
  def test_the_shipped_xau_pack_carries_the_three_limits_and_no_other_symbol_does(self):
    xau = rc.entry_risk_settings(_instrument_context("XAU", runtime_config))
    self.assertEqual((xau.case_b_max_shift_pips, xau.max_entry_distance_atr, xau.forming_card_max_distance_atr), (D("60"), D("1.5"), D("1")))
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      other = rc.entry_risk_settings(_instrument_context(symbol, runtime_config))
      self.assertEqual((other.case_b_max_shift_pips, other.max_entry_distance_atr, other.forming_card_max_distance_atr), (None, None, None), symbol)

  def test_a_missing_key_is_no_limit_and_a_bad_value_fails_at_load(self):
    settings = rc.parse_entry_risk({"mode": "enforce"})
    self.assertEqual((settings.case_b_max_shift_pips, settings.max_entry_distance_atr, settings.forming_card_max_distance_atr), (None, None, None))
    for key in ("case_b_max_shift_pips", "max_entry_distance_atr", "forming_card_max_distance_atr"):
      for bad in (0, -1, "x", True):
        with self.subTest(key=key, bad=bad), self.assertRaises(rc.EntryRiskConfigError) as raised:
          rc.parse_entry_risk({"mode": "enforce", key: bad})
        self.assertIn(f"execution.entry_risk.{key}", str(raised.exception))

  def test_both_refusals_are_planning_refusals_the_gate_counts(self):
    for code in (rc.CASE_B_SHIFT_TOO_FAR, rc.ENTRY_TOO_FAR_FROM_PRICE):
      self.assertIn(code, rc.RISK_REJECTION_CODES)
      self.assertIn(code, builder.PLANNING_REJECTIONS)
    self.assertEqual((rc.CASE_B_SHIFT_TOO_FAR, rc.ENTRY_TOO_FAR_FROM_PRICE), ("case_b_shift_too_far", "entry_too_far_from_price"))


class ShiftLimitTests(_Fixture):
  def test_a_shift_of_25_pips_is_published_buy_and_sell(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, _ = self.zone(direction, 85)
        quote = self.quote_behind_e1(direction, 0.5)
        policy = self.helper.policy(match, quote)
        self.assertEqual((policy.allowed, policy.measured["sl60_case"]), (True, "b"))
        self.assertAlmostEqual(policy.measured["entry_shift_beyond_zone_pips"], 25.0, places=3)
        plan = self.helper.build(match, quote)
        self.assertEqual(len(plan.entry.legs), 3)

  def test_a_shift_of_240_pips_is_refused_case_b_shift_too_far_and_nothing_is_built(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, stop = self.zone(direction, 300)
        quote = self.quote_behind_e1(direction, 0.5)
        policy = self.helper.policy(match, quote)
        self.assertEqual((policy.allowed, policy.reason_code), (False, rc.CASE_B_SHIFT_TOO_FAR))
        self.assertEqual(policy.measured["sl60_case"], "b")
        self.assertAlmostEqual(policy.measured["entry_shift_beyond_zone_pips"], 240.0, places=3)
        self.assertIn("240", policy.message)
        self.assertIn(str(stop), policy.message)
        with self.assertRaises(builder.TradePlanBuildRejected) as refused:
          self.helper.build(match, quote)
        self.assertEqual(refused.exception.reason_code, rc.CASE_B_SHIFT_TOO_FAR)

  def test_the_limit_is_inclusive_sixty_passes_and_sixty_one_is_refused(self):
    for shallow, allowed in ((120, True), (121, False)):
      with self.subTest(shallow=shallow):
        match, _ = self.zone("BUY", shallow)
        policy = self.helper.policy(match, self.quote_behind_e1("BUY", 0.5))
        self.assertEqual(policy.allowed, allowed)
        if not allowed:
          self.assertEqual(policy.reason_code, rc.CASE_B_SHIFT_TOO_FAR)

  def test_the_refusal_is_counted_and_logged_with_s_zone_e1_and_the_shift(self):
    match, stop = self.zone("BUY", 300)
    seen = []
    with self.assertLogs("app.autotrade.execution_policy", level="INFO") as logs:
      evaluate_execution_policy(
        match, spot_price=self.quote_behind_e1("BUY", 0.5), regime="trend", pip_size=0.1, cfg=self.cfg,
        executable_quote=self.quote_behind_e1("BUY", 0.5), metric_sink=lambda name, symbol, dims: seen.append((name, symbol, dims)),
      )
    self.assertIn((rc.CASE_B_SHIFT_TOO_FAR, "XAU", {"strategy": "supply_demand"}), [(n, s, {**d, "strategy": "supply_demand"}) for n, s, d in seen if n == rc.CASE_B_SHIFT_TOO_FAR])
    self.assertIn(("sl60_geometry", "XAU"), [(n, s) for n, s, _ in seen])
    line = next(row for row in logs.output if "case_b_shift_too_far" in row)
    self.assertIn(f"structural_invalidation={stop}", line)
    self.assertIn("zone=", line)
    self.assertIn("first_leg_shift_pips=240", line)
    self.assertIn("limit_pips=60", line)

  def test_case_a_and_case_c_are_untouched_by_the_limit(self):
    # case a (shallow edge within 60 pips of S) is still refused by case_a: refuse, not by the shift limit
    match, _ = self.zone("BUY", 45)
    policy = self.helper.policy(match, self.quote_behind_e1("BUY", 0.5))
    self.assertEqual(policy.reason_code, rc.CASE_A_REFUSED)

  def test_with_the_key_removed_a_far_ladder_is_planned_as_before(self):
    parse = rc.parse_entry_risk
    with mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(parse(section), case_b_max_shift_pips=None, max_entry_distance_atr=None)):
      match, _ = self.zone("BUY", 300)
      self.assertTrue(self.helper.policy(match, self.quote_behind_e1("BUY", 0.5)).allowed)


class DistanceToPriceTests(_Fixture):
  def test_a_quote_farther_than_one_and_a_half_atr_behind_e1_is_refused(self):
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, _ = self.zone(direction, 85)
        far = self.quote_behind_e1(direction, 2.0)
        policy = self.helper.policy(match, far)
        self.assertEqual((policy.allowed, policy.reason_code), (False, rc.ENTRY_TOO_FAR_FROM_PRICE))
        self.assertAlmostEqual(policy.measured["entry_distance_atr"], 2.0, places=2)
        with self.assertRaises(builder.TradePlanBuildRejected) as refused:
          self.helper.build(match, far)
        self.assertEqual(refused.exception.reason_code, rc.ENTRY_TOO_FAR_FROM_PRICE)
        self.assertIn("execution.entry_risk.max_entry_distance_atr", str(refused.exception))

  def test_one_and_a_half_atr_exactly_passes_and_it_is_counted_and_logged_when_refused(self):
    match, _ = self.zone("BUY", 85)
    self.assertTrue(self.helper.policy(match, self.quote_behind_e1("BUY", 1.5)).allowed)
    seen = []
    quote = self.quote_behind_e1("BUY", 1.6)
    with self.assertLogs("app.autotrade.execution_policy", level="INFO") as logs:
      evaluate_execution_policy(match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote, metric_sink=lambda *row: seen.append(row))
    self.assertIn(rc.ENTRY_TOO_FAR_FROM_PRICE, [row[0] for row in seen])
    self.assertTrue(any("entry_too_far_from_price" in row and "distance_atr=1.60" in row for row in logs.output))

  def test_a_quote_already_at_or_through_e1_is_not_judged_here(self):
    # case d: the route's own handling applies (a market fill inside the ladder, or price_through_entry); the gate measures only how far price has to come BACK to E1
    match, _ = self.zone("BUY", 85)
    for quote in (float(STOP_BUY + E1_OFFSET), float(STOP_BUY + E1_OFFSET - D("0.5"))):
      with self.subTest(quote=quote):
        policy = self.helper.policy(match, quote)
        self.assertNotEqual(policy.reason_code, rc.ENTRY_TOO_FAR_FROM_PRICE)

  def test_a_missing_atr_is_not_guessed(self):
    self.assertIsNone(rc.entry_distance_atr(direction="BUY", first_leg=3886.0, quote=3900.0, atr=0, pip_size=0.1))
    self.assertEqual(rc.entry_distance_atr(direction="BUY", first_leg=3886.0, quote=3880.0, atr=3, pip_size=0.1), D(0))
    self.assertEqual(rc.entry_distance_atr(direction="SELL", first_leg=3944.0, quote=3950.0, atr=3, pip_size=0.1), D(0))
    self.assertEqual(rc.entry_distance_atr(direction="SELL", first_leg=3944.0, quote=3938.0, atr=3, pip_size=0.1), D(2))


class FormingCardTests(_Fixture):
  def test_the_card_is_held_back_beyond_one_atr_and_sent_within_it(self):
    for direction in ("BUY", "SELL"):
      for multiple, deferred in ((0.5, False), (1.0, False), (1.2, True), (1.5, True)):
        with self.subTest(direction=direction, multiple=multiple):
          match, _ = self.zone(direction, 85)
          policy = self.helper.policy(match, self.quote_behind_e1(direction, multiple))
          self.assertTrue(policy.allowed)
          self.assertEqual(policy.measured["forming_card_deferred"], deferred)
          self.assertAlmostEqual(policy.measured["forming_card_distance_atr"], multiple, places=2)



try:
  import fakeredis.aioredis as fake_aioredis  # noqa: F401
  import lupa  # noqa: F401
  HAVE_FAKEREDIS = True
except ImportError:  # pragma: no cover - environments without the test extras
  HAVE_FAKEREDIS = False

if HAVE_FAKEREDIS:
  import copy
  import datetime
  import time

  from app.autotrade import worker
  from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
  from app.autotrade.setup_lifecycle import active_thesis_key, load_setup
  from app.autotrade.worker import AutoTradeSpot, _publish_trade_plan_v8
  from tests.test_f1_reaction_freshness import SELL as F1_SELL
  from tests.test_f1_reaction_freshness import match_of


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class WorkerPublishTests(unittest.IsolatedAsyncioTestCase):
  """The production adapter, policy, builder and ``worker._publish_trade_plan_v8`` on the SHIPPED pack, against an in-memory Redis; only the news calendar, the Postgres writes, the
  Telegram card and the worker's clock are replaced (the harness of ``tests.test_f1_reaction_freshness``). The real SELL FVG of 8 Dec 2026 is a case-b setup (its far side is 68.9
  pips from S): its ladder rests deeper than Go's zone."""

  def setUp(self):
    self.cards = []

    async def no_news(symbol, now):
      return None

    async def keep_snapshot(snapshot):
      return True

    async def card(client, match, **kwargs):
      self.cards.append(match.match_id)
      return 1

    patches = [
      mock.patch.object(worker, "_news_guard_hit", no_news),
      mock.patch.object(worker, "record_plan_snapshot", keep_snapshot),
      mock.patch("app.autotrade.setup_card.ensure_plan_published_root_card", card),
    ]
    for patch in patches:
      patch.start()
      self.addCleanup(patch.stop)

  def trade(self, *, stop, atr):
    """The real SELL FVG of 8 Dec 2026 with its structural invalidation moved to ``stop`` (price) and its ATR set: Go's zone stays 3776.97-3781.95 and the quote must be inside it for the
    setup to be eligible, so a stop 45 pips above the zone's proximal edge puts E1 (S - 60 pips) at 3781.47, 4.5 above the zone's low edge: a shift of 45 pips."""
    trade = copy.deepcopy(F1_SELL)
    trade["envelope"]["payload"]["invalidation"]["price"] = stop
    trade["envelope"]["payload"]["technical_context"]["atr"] = atr
    trade["envelope"]["payload"]["structure"]["high"] = round(stop - 5.0, 2)  # the level L stays 50 pips from S: E1 (S - 60) is on the right side of it, so this is case b, never case c
    return trade

  async def run_at(self, trade, quote, *, client=None, age_minutes=20):
    client = client or fake_aioredis.FakeRedis(decode_responses=True)
    match = match_of(trade)
    created = trade["envelope"]["payload"]["created_at"]
    clock = created + 300 + int(age_minutes * 60)

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    if await load_setup(client, match.match_id) is None:
      await GoOpportunityPolicy._store_match(client, match, created + 330)
      await GoOpportunityPolicy._advance_setup(client, match)
    await client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": []}))
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": 10000.0, "updated_at": time.time(), "group_ids": [], "ready": True}))
    bid, ask = quote - 0.06, quote + 0.06
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=quote, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans, match, client

  async def test_a_plan_within_one_atr_of_its_first_leg_sends_its_card(self):
    trade = self.trade(stop=3787.47, atr=3.835)
    plan_id, plans, match, _ = await self.run_at(trade, 3780.5)  # E1 3781.47 is 0.27 ATR above the quote
    self.assertIsNotNone(plan_id)
    self.assertEqual(plans[0]["entry"]["legs"][0]["price"], "3781.47")
    self.assertEqual(self.cards, [match.match_id])

  async def test_a_plan_between_one_and_one_and_a_half_atr_is_published_without_its_card(self):
    trade = self.trade(stop=3787.47, atr=3.835)
    plan_id, plans, match, client = await self.run_at(trade, 3777.2)  # E1 is 1.13 ATR above the quote
    self.assertIsNotNone(plan_id)
    self.assertEqual(len(plans), 1, "the plan itself is on the stream")
    self.assertEqual(self.cards, [], "no Telegram card until the order activates")
    self.assertEqual(await client.hget("auto_trade:metrics:XAU", "forming_card_deferred"), "1")

  async def test_a_plan_beyond_one_and_a_half_atr_is_refused_and_holds_nothing(self):
    far = self.trade(stop=3787.47, atr=2.0)  # the same ladder, a quieter market: E1 is 2.2 ATR above the quote
    plan_id, plans, match, client = await self.run_at(far, 3777.2)
    self.assertIsNone(plan_id)
    self.assertEqual(plans, [], "no plan")
    self.assertEqual(self.cards, [], "no card")
    self.assertIsNone(await client.get(active_thesis_key("XAU", match.thesis_id)), "the thesis claim is released")
    self.assertEqual(await client.hget("auto_trade:metrics:XAU:entry_too_far_from_price", "strategy=fvg"), "1")
    # nothing of the refused plan is left holding the entry corridor (the 45-minute same-direction reservation) either
    from app.autotrade.entry_overlap import entry_overlap_key

    reservations = await client.get(entry_overlap_key("XAU"))
    self.assertIn(reservations, (None, "", "[]"))

  async def test_a_shift_beyond_the_limit_is_refused_at_the_worker_too(self):
    plan_id, plans, match, client = await self.run_at(self.trade(stop=3795.0, atr=3.835), 3778.0)  # E1 3789.0 is 120 pips above Go's low edge
    self.assertIsNone(plan_id)
    self.assertEqual(plans, [])
    self.assertEqual(self.cards, [])
    self.assertIsNone(await client.get(active_thesis_key("XAU", match.thesis_id)))
    self.assertEqual(await client.hget("auto_trade:metrics:XAU:case_b_shift_too_far", "strategy=fvg"), "1")


class WhatIsNotTouchedTests(unittest.TestCase):
  def test_a_scalp_plan_is_identical_with_and_without_the_keys(self):
    parse = rc.parse_entry_risk
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, spot, _ = scalp.scalp_match(direction, 35)
        shipped = scalp.build(match, spot).to_dict()
        with mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(
          parse(section), case_b_max_shift_pips=None, max_entry_distance_atr=None, forming_card_max_distance_atr=None,
        )):
          without = scalp.build(scalp.scalp_match(direction, 35)[0], spot).to_dict()
        self.assertEqual(json.dumps(shipped, sort_keys=True, default=str), json.dumps(without, sort_keys=True, default=str))

  def test_the_policy_of_an_fx_pair_never_reads_the_keys(self):
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      settings = rc.entry_risk_settings(_instrument_context(symbol, runtime_config))
      self.assertFalse(settings.enforced, symbol)


if __name__ == "__main__":
  unittest.main()
