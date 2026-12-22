"""Dynamic exits (owner, 16 Dec 2026): XAU keeps the 4-level ladder only where the technical structure in front of the entry can hold it; otherwise it takes two.

Run from ``algo-bot``:  ``python -m unittest tests.test_dynamic_targets``. The policy cases run the production execution policy on the real Key Level opportunity of the KL12 fixture;
the admission cases run the production adapter, target-room check, policy, plan builder and ``worker._publish_trade_plan_v8`` on the real production envelopes of the F1 fixture, against
an in-memory Redis (fakeredis + lupa) with an opposing barrier in Go's zone book; only the news calendar, the Postgres writes and the worker's wall clock are replaced.
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade.execution_policy import evaluate_execution_policy, room_cap_pips  # noqa: E402
from app.core import instrument_geometry  # noqa: E402
from app.runtime.instruments import EffectiveInstrumentError, _validate_room_reduced_ladder  # noqa: E402
from tests.test_f1_reaction_freshness import BUY, inside_quote  # noqa: E402
from tests.test_kl12_strategy_targeting import XAU, kl_match  # noqa: E402
from tests.test_tl_live2_single_price import parse  # noqa: E402
from tests import q2b_support  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: F401
  import lupa  # noqa: F401
  HAVE_FAKEREDIS = True
except ImportError:  # pragma: no cover
  HAVE_FAKEREDIS = False

if HAVE_FAKEREDIS:
  from app.autotrade import worker
  from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
  from app.autotrade.worker import AutoTradeSpot, _publish_trade_plan_v8


class ConfigTests(unittest.TestCase):
  def test_xau_declares_the_reduced_ladder_and_fx_does_not(self):
    xau = instrument_geometry.instrument_runtime("XAU").targeting
    self.assertEqual((tuple(xau.room_reduced_target_r_multiples), tuple(xau.room_reduced_close_ratios)), ((1.0, 2.0), (0.5, 0.5)))
    self.assertEqual(tuple(xau.target_r_multiples), (1.0, 2.0, 3.0, 4.0))
    self.assertIsNone(getattr(instrument_geometry.instrument_runtime("EURUSD").targeting, "room_reduced_target_r_multiples", None))

  def test_bad_values_fail_at_load(self):
    full = {"target_r_multiples": (1.0, 2.0, 3.0, 4.0)}
    bad = [
      {"room_reduced_target_r_multiples": [1.0, 2.0]},  # one without the other
      {"room_reduced_target_r_multiples": [1.0, 2.0], "room_reduced_close_ratios": [1.0]},
      {"room_reduced_target_r_multiples": [2.0, 1.0], "room_reduced_close_ratios": [0.5, 0.5]},
      {"room_reduced_target_r_multiples": [1.0, 2.0], "room_reduced_close_ratios": [0.6, 0.6]},
      {"room_reduced_target_r_multiples": [1.0, 2.0], "room_reduced_close_ratios": [0.0, 1.0]},
      {"room_reduced_target_r_multiples": [1.0, 4.0], "room_reduced_close_ratios": [0.5, 0.5]},  # not shorter than the full ladder
      {"room_reduced_target_r_multiples": [1.0, "x"], "room_reduced_close_ratios": [0.5, 0.5]},
    ]
    for targeting in bad:
      with self.subTest(targeting=targeting), self.assertRaises(EffectiveInstrumentError):
        _validate_room_reduced_ladder("XAU", {**full, **targeting})
    _validate_room_reduced_ladder("XAU", dict(full))  # none declared: fine


class PolicyTests(unittest.TestCase):
  def evaluate(self, room):
    match, spot = kl_match()
    return evaluate_execution_policy(match, spot_price=spot, regime="trend", pip_size=0.1, cfg=XAU, executable_quote=spot, available_target_room_pips=room).measured

  def test_room_for_four_r_keeps_the_four_level_ladder(self):
    for room in (None, 240.0, 1000.0):
      with self.subTest(room=room):
        measured = self.evaluate(room)
        self.assertEqual(measured["planned_target_r_multiples"], ["1.0", "2.0", "3.0", "4.0"])
        self.assertEqual(measured["planned_target_close_ratios"], ["0.4", "0.2", "0.2", "0.2"])
        self.assertFalse(measured["target_room_reduced_ladder"])
        self.assertEqual(measured["breakeven_after_r"], 1.0)

  def test_room_for_two_r_but_not_four_takes_two_targets_with_break_even_after_the_first(self):
    for room in (120.0, 180.0, 239.9):
      with self.subTest(room=room):
        measured = self.evaluate(room)
        self.assertEqual(measured["planned_target_r_multiples"], ["1.0", "2.0"])
        self.assertEqual(measured["planned_target_pips"], ["60.0", "120.0"])
        self.assertEqual(measured["planned_target_close_ratios"], ["0.5", "0.5"])
        self.assertEqual(measured["breakeven_after_r"], 1.0)
        self.assertTrue(measured["target_room_reduced_ladder"])
        self.assertFalse(measured["target_room_fallback_used"])

  def test_below_two_r_the_existing_single_target_and_refusal_stand(self):
    single = self.evaluate(60.0)
    self.assertEqual((single["planned_target_r_multiples"], single["planned_target_close_ratios"], single["breakeven_after_r"]), (["1.0"], ["1.0"], None))
    self.assertFalse(single["target_room_reduced_ladder"])
    match, spot = kl_match()
    refused = evaluate_execution_policy(match, spot_price=spot, regime="trend", pip_size=0.1, cfg=XAU, executable_quote=spot, available_target_room_pips=40.0)
    self.assertEqual((refused.allowed, refused.reason_code), (False, "fixed_rr_room_insufficient"))

  def test_the_cap_is_taken_from_the_barrier_in_front_of_a_non_scalp_plan_only(self):
    xau = instrument_geometry.instrument_runtime("XAU").targeting
    eur = instrument_geometry.instrument_runtime("EURUSD").targeting
    barrier = SimpleNamespace(opposing_entry=object(), measured={"room_pips": 123.4})
    self.assertEqual(room_cap_pips(xau, barrier, scalp=False), 123.4)
    self.assertIsNone(room_cap_pips(xau, barrier, scalp=True), "scalps keep their own 1R/2R")
    self.assertIsNone(room_cap_pips(xau, SimpleNamespace(opposing_entry=None, measured={"room_pips": 5.0}), scalp=False), "no barrier: the full ladder")
    self.assertIsNone(room_cap_pips(eur, barrier, scalp=False), "an instrument with no reduced ladder is unchanged")
    self.assertIsNone(room_cap_pips(xau, SimpleNamespace(opposing_entry=object(), measured={"room_pips": float("nan")}), scalp=False))
    self.assertIsNone(room_cap_pips(xau, SimpleNamespace(opposing_entry=object(), measured={}), scalp=False))


def barrier(low, high):
  return {"side": "sell", "low": low, "high": high, "tier": "zone", "score": 5.0, "touches": 3, "members": []}


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class AdmissionTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    async def no_news(symbol, now):
      return None

    async def keep_snapshot(snapshot):
      return True

    async def quiet_day(**kwargs):
      return {"roll": 0, "r": 0.0, "trades": 0, "usd": 0.0}

    from app.autotrade import live_gate

    for patch in (mock.patch.object(worker, "_news_guard_hit", no_news), mock.patch.object(worker, "record_plan_snapshot", keep_snapshot),
                  mock.patch.object(live_gate, "day_realized", quiet_day)):
      patch.start()
      self.addCleanup(patch.stop)

  async def publish(self, *, barrier_above=None):
    """A BUY (the F1 fixture's FVG) with Go's zone book holding one opposing supply zone ``barrier_above`` price units above the entry zone's top, or none."""
    client = fake_aioredis.FakeRedis(decode_responses=True)
    raw = copy.deepcopy(BUY["envelope"])
    created = raw["payload"]["created_at"]
    match = go.build_strategy_match(parse(raw), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=created + 330)
    clock = created + 330
    top = raw["payload"]["entry"]["high"]
    barriers = [] if barrier_above is None else [barrier(round(top + barrier_above, 2), round(top + barrier_above + 4.0, 2))]

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    await GoOpportunityPolicy._store_match(client, match, created + 330)
    await GoOpportunityPolicy._advance_setup(client, match)
    await client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": barriers}))
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": 5000.0, "updated_at": time.time(), "group_ids": [], "ready": True}))
    bid, ask = inside_quote(BUY)
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans

  def shape(self, plan):
    return ([t["target_id"] for t in plan["targets"]], [t["close_ratio"] for t in plan["targets"]], plan["management"]["be_after_target_id"])

  async def test_no_barrier_keeps_four_levels(self):
    plan_id, plans = await self.publish()
    self.assertIsNotNone(plan_id)
    self.assertEqual(self.shape(plans[0]), (["TP1", "TP2", "TP3", "TP4"], ["0.4", "0.2", "0.2", "0.2"], "TP1"))

  async def test_a_distant_barrier_keeps_four_levels(self):
    plan_id, plans = await self.publish(barrier_above=60.0)
    self.assertIsNotNone(plan_id)
    self.assertEqual(len(plans[0]["targets"]), 4)

  async def test_a_nearer_barrier_takes_two_targets_at_one_and_two_r(self):
    plan_id, plans = await self.publish(barrier_above=16.0)
    self.assertIsNotNone(plan_id)
    plan = plans[0]
    self.assertEqual(self.shape(plan), (["TP1", "TP2"], ["0.5", "0.5"], "TP1"))
    risk = abs(float(plan["entry"]["legs"][0]["price"]) - float(plan["stop"]["price"]))
    first, second = (abs(float(t["price"]) - float(plan["entry"]["legs"][0]["price"])) for t in plan["targets"])
    self.assertAlmostEqual(first / risk, 1.0, delta=0.15)
    self.assertAlmostEqual(second / risk, 2.0, delta=0.3)
    # the stop, the entry ladder and the size are exactly those of the four-level plan
    _, wide = await self.publish(barrier_above=60.0)
    for key in ("stop", "entry", "risk", "sizing"):
      self.assertEqual(json.dumps(plan[key], sort_keys=True), json.dumps(wide[0][key], sort_keys=True), key)


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
