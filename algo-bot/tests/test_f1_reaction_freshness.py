"""F1: a confirmed reaction may be entered for ``execution.reaction_freshness.max_minutes`` after its confirmation bar closed (standard XAU, 60).

Run from ``algo-bot``:  ``python -m unittest tests.test_f1_reaction_freshness``.

The opportunities are real: standard XAU trades of 8 Dec 2026 entered 80 to 507 minutes after their confirmation and stopped out (tests/fixtures). The planning and
admission cases run the production adapter, execution policy, plan builder and ``worker._publish_trade_plan_v8`` against an in-memory Redis; only the news calendar,
the Postgres writes and the worker's wall clock are replaced.
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import time
import unittest
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import trade_plan_builder as builder  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade import reaction_freshness as rf  # noqa: E402
from tests.test_tl_live2_single_price import XAU_M5_BUY, parse, with_execution  # noqa: E402
from tests import q2b_support  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: F401
  import lupa  # noqa: F401
  HAVE_FAKEREDIS = True
except ImportError:  # pragma: no cover - environments without the test extras
  HAVE_FAKEREDIS = False

if HAVE_FAKEREDIS:
  from app.autotrade import worker
  from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
  from app.autotrade.setup_lifecycle import active_thesis_key, load_setup
  from app.autotrade.worker import AutoTradeSpot, _publish_trade_plan_v8

with open(os.path.join(os.path.dirname(__file__), "fixtures", "f1_stale_fills_xau_2026-12-08.json"), encoding="utf-8") as handle:
  TRADES = json.load(handle)["trades"]

BUY = next(t for t in TRADES if t["strategy"] == "FVG" and t["direction"] == "BUY")
SELL = next(t for t in TRADES if t["direction"] == "SELL")
ON = rf.FreshnessSettings(mode="enforce", max_minutes=60)


def match_of(trade):
  raw = trade["envelope"]
  return go.build_strategy_match(parse(raw), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=raw["payload"]["created_at"] + 330)


def inside_quote(trade):
  """A quote inside the zone, 40% of its width from the shallow edge. PR-SL60 recalculates the entry of a zone whose far side is more than 60 pips from the stop (the SELL
  fixture: 68.9 pips) into a ladder deeper than Go's zone; a quote at the middle of Go's zone then sits in the last 35% of that ladder, where the worker holds the limit
  entry (required_limit_side_unavailable, today's rule, unchanged). 40% is inside the zone and the recalculated ladder alike."""
  zone = trade["envelope"]["payload"]["entry"]
  shallow, deep = (zone["high"], zone["low"]) if trade["direction"] == "BUY" else (zone["low"], zone["high"])
  point = round(shallow + (deep - shallow) * 0.4, 2)
  return point - 0.06, point + 0.06


class SettingsTests(unittest.TestCase):
  def test_bad_values_fail_closed(self):
    for minutes in (0, -1, 4, 1441, 60.5, "60", True, None):
      with self.subTest(minutes=minutes), self.assertRaises(rf.ReactionFreshnessConfigError):
        rf.parse_reaction_freshness({"mode": "enforce", "max_minutes": minutes})
    for section in ({"mode": "shadow"}, {"mode": True}, {"mode": "enforce", "minutes": 60}, "enforce"):
      with self.subTest(section=section), self.assertRaises(rf.ReactionFreshnessConfigError):
        rf.parse_reaction_freshness(section)

  def test_good_values(self):
    self.assertFalse(rf.parse_reaction_freshness(None).enforced)
    self.assertFalse(rf.parse_reaction_freshness({"mode": False}).enforced)  # an unquoted YAML off
    for minutes in (5, 60, 1440):
      self.assertEqual(rf.parse_reaction_freshness({"mode": "enforce", "max_minutes": minutes}).max_minutes, minutes)

  def test_the_shipped_configuration_enforces_xau_only(self):
    from app.core import instrument_geometry

    self.assertEqual(rf.freshness_settings(instrument_geometry.instrument_runtime("XAU")), ON)
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      self.assertFalse(rf.freshness_settings(instrument_geometry.instrument_runtime(symbol)).enforced, symbol)


class RuleTests(unittest.TestCase):
  def test_the_age_is_counted_from_the_close_of_the_confirmation_bar(self):
    match = match_of(BUY)
    created = BUY["envelope"]["payload"]["created_at"]
    self.assertEqual(rf.confirmation_close_ts(match), created + 300)
    self.assertFalse(rf.is_stale(match, ON, created + 300 + 3600))
    self.assertTrue(rf.is_stale(match, ON, created + 300 + 3601))

  def test_every_real_trade_of_the_fixture_was_entered_too_late(self):
    for trade in TRADES:
      with self.subTest(trade=trade["plan_id"][:20]):
        match = match_of(trade)
        self.assertTrue(rf.applies(match, ON))
        self.assertTrue(rf.is_stale(match, ON, trade["first_fill_at"]))

  def test_scalps_one_price_trendline_and_fx_are_outside_the_rule(self):
    match = match_of(BUY)
    self.assertTrue(rf.in_scope(match))
    raw = with_execution(XAU_M5_BUY[1](), XAU_M5_BUY[2])
    trendline = go.build_strategy_match(parse(raw), profile=go.REVIEWED_SCOPES["trendline"], now=raw["payload"]["created_at"] + 30)
    self.assertFalse(rf.in_scope(trendline))
    from dataclasses import replace

    self.assertFalse(rf.in_scope(replace(match, symbol="EURUSD")))
    self.assertFalse(rf.in_scope(replace(match, strategy="Range Scalp")))
    self.assertFalse(rf.in_scope(replace(match, strategy="Impulse Pullback Scalp")))
    self.assertFalse(rf.in_scope(replace(match, tags=())))


class ApproachBodyTests(unittest.TestCase):
  BARS = [(i * 300, 100.0, 101.0, 99.0, 100.0) for i in range(20)] + [(20 * 300, 100.0, 100.0, 97.0, 97.0), (21 * 300, 97.0, 120.0, 97.0, 120.0)]

  def test_positive_when_the_bar_moved_against_the_trade_and_only_closed_bars_count(self):
    fill = 21 * 300 + 10  # the bar opened at 21*300 is still forming
    buy = rf.approach_body_atr(self.BARS, direction="BUY", fill_ts=fill)
    sell = rf.approach_body_atr(self.BARS, direction="SELL", fill_ts=fill)
    self.assertGreater(buy, 1.0)
    self.assertEqual(sell, -buy)
    self.assertIsNone(rf.approach_body_atr(self.BARS[:10], direction="BUY", fill_ts=fill))


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class AdmissionTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.snapshots = []

    async def no_news(symbol, now):
      return None

    async def keep_snapshot(snapshot):
      self.snapshots.append(snapshot)
      return True

    patches = [mock.patch.object(worker, "_news_guard_hit", no_news), mock.patch.object(worker, "record_plan_snapshot", keep_snapshot)]
    for patch in patches:
      patch.start()
      self.addCleanup(patch.stop)

  async def run_at(self, trade, age_minutes, *, client=None, quote=None):
    """One worker pass ``age_minutes`` after the confirmation bar closed, the quote inside the zone."""
    client = client or fake_aioredis.FakeRedis(decode_responses=True)
    raw = copy.deepcopy(trade["envelope"])
    match = match_of(trade)
    created = raw["payload"]["created_at"]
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
    bid, ask = quote or inside_quote(trade)
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans, match, client

  async def test_59_minutes_publishes_with_an_entry_window_ending_at_60(self):
    for trade in (BUY, SELL):
      with self.subTest(direction=trade["direction"]):
        plan_id, plans, match, _ = await self.run_at(trade, 59)
        self.assertIsNotNone(plan_id)
        created = trade["envelope"]["payload"]["created_at"]
        self.assertEqual(plans[0]["entry"]["expires_at"], created + 300 + 3600)
        self.assertEqual(plans[0]["expires_at"], match.expires_at, "only the entry window is capped")
        admission = self.snapshots[-1]["admission"]
        self.assertEqual((admission["confirmation_age_seconds_at_publish"], admission["reaction_freshness_max_minutes"]), (59 * 60, 60))

  async def test_61_minutes_expires_reaction_stale(self):
    for trade in (BUY, SELL):
      with self.subTest(direction=trade["direction"]):
        plan_id, plans, match, client = await self.run_at(trade, 61)
        self.assertIsNone(plan_id)
        self.assertEqual(plans, [])
        record = await load_setup(client, match.match_id)
        self.assertEqual(record.state, "expired")
        self.assertEqual(await client.hget("auto_trade:metrics:XAU:reaction_freshness_expired", f"stage=waiting:strategy={match.strategy.lower().replace(' ', '_')}"), "1")
        self.assertIsNone(await client.get(active_thesis_key("XAU", match.thesis_id)))

  async def test_a_setup_waiting_outside_its_zone_expires_too(self):
    far = (3790.00, 3790.12)
    plan_id, _, match, client = await self.run_at(BUY, 20, quote=far)
    self.assertIsNone(plan_id)
    self.assertNotEqual((await load_setup(client, match.match_id)).state, "expired")
    plan_id, plans, match, client = await self.run_at(BUY, 75, client=client, quote=far)
    self.assertEqual((await load_setup(client, match.match_id)).state, "expired")
    self.assertEqual(plans, [])

  async def test_the_real_stale_losers_never_become_plans(self):
    for trade in TRADES:
      with self.subTest(trade=trade["plan_id"][:20]):
        age = (trade["first_fill_at"] - trade["envelope"]["payload"]["created_at"] - 300) / 60
        plan_id, plans, _, _ = await self.run_at(trade, age)
        self.assertIsNone(plan_id)
        self.assertEqual(plans, [])

  async def test_a_published_setup_is_never_expired_by_this_rule(self):
    plan_id, _, match, client = await self.run_at(BUY, 30)
    self.assertIsNotNone(plan_id)
    state = (await load_setup(client, match.match_id)).state
    await self.run_at(BUY, 300, client=client)
    self.assertEqual((await load_setup(client, match.match_id)).state, state)

  async def test_an_unfilled_capped_plan_gives_its_thesis_back(self):
    plan_id, _, match, client = await self.run_at(BUY, 30)
    key = active_thesis_key("XAU", match.thesis_id)
    self.assertIsNotNone(await client.get(key))
    self.assertFalse(await rf.release_thesis_after_unfilled_expiry(client, {"type": "order_filled", "group_id": plan_id}))
    self.assertTrue(await rf.release_thesis_after_unfilled_expiry(client, {"type": "plan_expired", "group_id": plan_id}))
    self.assertIsNone(await client.get(key))

  async def test_mode_off_is_the_previous_behaviour(self):
    with mock.patch.object(rf, "freshness_settings", lambda cfg: rf.FreshnessSettings()):
      plan_id, plans, match, client = await self.run_at(BUY, 400)
      self.assertIsNotNone(plan_id)
      self.assertEqual(plans[0]["entry"]["expires_at"], match.expires_at)
      self.assertNotIn("reaction_freshness_max_minutes", self.snapshots[-1]["admission"])
      self.assertFalse(await rf.release_thesis_after_unfilled_expiry(client, {"type": "plan_expired", "group_id": plan_id}))

  async def test_the_builder_refuses_a_window_that_is_already_over(self):
    from decimal import Decimal

    from app.autotrade import units
    from app.core import instrument_geometry

    _, _, match, _ = await self.run_at(BUY, 30)
    deadline = rf.deadline_ts(match, ON)
    bid, ask = inside_quote(BUY)
    with self.assertRaises(builder.TradePlanBuildRejected) as caught:
      builder.build_trade_plan_from_strategy_match(
        match, plan_id=f"v8:{match.match_id}", setup_id=match.match_id, thesis_id=match.thesis_id, pip_size=Decimal(str(units.pip_size("XAU"))),
        spot_price=ask, executable_quote=ask, publication_ts=deadline, regime=None, max_volume=100000, cfg=instrument_geometry.instrument_runtime("XAU"),
      )
    self.assertEqual(caught.exception.reason_code, rf.REACTION_STALE)


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class FillEvidenceTests(unittest.IsolatedAsyncioTestCase):
  async def test_the_first_fill_is_stamped_with_age_and_approach(self):
    from app.persistence import store

    client = fake_aioredis.FakeRedis(decode_responses=True)
    confirmed, filled = 90_000, 90_000 + 300 + 4000
    plan = {"symbol": "XAU", "exposure_lane": "standard", "analysis": {"confirmation_bar_ts": confirmed, "confirmation_timeframe": "M5", "direction": "BUY"}}
    await client.set("execution:plan:v8:go_x", json.dumps(plan))
    for i in range(20):
      opened = filled - 300 * (20 - i)
      bar = {"t": opened, "o": 100.0, "h": 101.0, "l": 99.0, "c": 99.0 if i == 19 else 100.0, "v": 1}
      await client.zadd("bars:XAU:M5", {json.dumps(bar): opened})
    stamped = {}

    async def first_fill(group_id):
      return filled

    async def stamp(group_id, **values):
      stamped.update(values)

    with mock.patch.object(store, "first_fill_to_stamp", first_fill), mock.patch.object(store, "stamp_fill_reaction_evidence", stamp):
      self.assertTrue(await rf.stamp_fill_evidence(client, {"type": "order_filled", "group_id": "v8:go_x"}))
    self.assertEqual(stamped["confirmation_age_seconds"], 4000)
    self.assertGreater(stamped["approach_body_atr"], 0)


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
