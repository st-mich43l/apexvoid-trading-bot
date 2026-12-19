"""PR-SD1: Supply/Demand enter on a lower-timeframe change of character inside a window above the structural stop S (``execution.ltf_choch_entry``).

Run from ``algo-bot``:  ``python -m unittest tests.test_sd1_ltf_choch``.

The two opportunities are real tap envelopes of the Go engine (tests/fixtures/sd1_tap_xau.json). The M1 bars after the tap are synthetic, written as offsets from S in
dollars (XAU: 10 pips), so one BUY script and its mirror prove both directions. The admission cases run the production adapter, ``worker._publish_trade_plan_v8``,
execution policy and plan builder against an in-memory Redis; only the news calendar, the Postgres write and the worker's wall clock are replaced.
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

from app.analysis_client.provenance import CATALOG_TAG  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade import ltf_choch  # noqa: E402
from app.autotrade.execution_confirmation import confirmation_policy_for  # noqa: E402
from app.core import instrument_geometry  # noqa: E402
from tests.test_tl_live2_single_price import parse  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: F401
  import lupa  # noqa: F401
  HAVE_FAKEREDIS = True
except ImportError:  # pragma: no cover - environments without the test extras
  HAVE_FAKEREDIS = False

if HAVE_FAKEREDIS:
  from app.autotrade import worker
  from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
  from app.autotrade.setup_lifecycle import load_setup
  from app.autotrade.worker import AutoTradeSpot, _publish_trade_plan_v8

with open(os.path.join(os.path.dirname(__file__), "fixtures", "sd1_tap_xau.json"), encoding="utf-8") as handle:
  TAPS = json.load(handle)
DIRECTIONS = ("BUY", "SELL")

# (open, high, low, close) of the M1 bars from the tap on, in dollars beyond S. Price slides into the window (S+4..S+6), makes a swing high at bar 5 (S+5.0) and
# bar 8 closes through it at S+5.6 with a full body.
SLIDE = [(9.0, 9.2, 8.0, 8.2), (8.2, 8.3, 6.5, 6.7), (6.7, 6.8, 4.8, 5.0), (4.9, 4.9, 4.2, 4.4), (4.4, 4.6, 4.2, 4.5),
         (4.5, 5.0, 4.4, 4.7), (4.7, 4.8, 4.3, 4.5), (4.5, 4.7, 4.3, 4.6)]
CHOCH = SLIDE + [(4.6, 5.7, 4.5, 5.6)]
CHOCH_PAST_THE_WINDOW = SLIDE + [(4.6, 7.0, 4.5, 6.8)]
CLOSE_BEYOND_S = SLIDE[:3] + [(5.0, 5.0, -0.5, -0.3)]


def match_of(direction):
  raw = TAPS[direction]
  return go.build_strategy_match(parse(copy.deepcopy(raw)), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=raw["payload"]["created_at"] + 330)


def price(match, offset):
  sign = 1 if match.direction == "BUY" else -1
  return round(float(match.go_invalidation_price) + sign * offset, 2)


def bar(match, t, offsets):
  open_, high, low, close = (price(match, v) for v in offsets)
  if match.direction == "SELL":
    high, low = low, high
  return ltf_choch.Bar(t, open_, high, low, close)


class SettingsTests(unittest.TestCase):
  def test_the_shipped_configuration(self):
    settings = ltf_choch.entry_settings(instrument_geometry.instrument_runtime("XAU"))
    self.assertEqual(settings.enabled_strategies, ("supply", "demand"))
    self.assertEqual(ltf_choch.window_pips(instrument_geometry.instrument_runtime("XAU"), settings), (40.0, 60.0))
    # FX has no fixed stop: the window is its stop envelope
    self.assertEqual(ltf_choch.window_pips(instrument_geometry.instrument_runtime("EURUSD"), settings), (12.0, 20.0))

  def test_bad_values_fail_closed(self):
    for section in (
      {"window_near_pips": 60, "window_far_pips": 40}, {"window_near_pips": 0}, {"ltf_for": {"M5": "M15"}}, {"pivot_bars": 0},
      {"min_body_fraction": 1.5}, {"enabled_strategies": "supply"}, {"window": 60}, "on",
    ):
      with self.subTest(section=section), self.assertRaises(ltf_choch.LtfChochConfigError):
        ltf_choch.parse_ltf_choch(section)
    self.assertEqual(ltf_choch.parse_ltf_choch(None).enabled_strategies, ())

  def test_only_tapped_supply_and_demand_are_in_scope(self):
    from dataclasses import replace

    settings = ltf_choch.entry_settings(instrument_geometry.instrument_runtime("XAU"))
    for direction in DIRECTIONS:
      match = match_of(direction)
      self.assertTrue(ltf_choch.applies(match, settings))
      policy = confirmation_policy_for(match)
      self.assertEqual((policy.m1_required_on_retest, policy.m5_authoritative, policy.allow_same_cycle_publish), (True, False, False))
      other = replace(match, tags=tuple(CATALOG_TAG + "order_block" if t.startswith(CATALOG_TAG) else t for t in match.tags))
      self.assertFalse(ltf_choch.applies(other, settings))


class ChochRuleTests(unittest.TestCase):
  """The pure rule, BUY and its SELL mirror."""

  def verdict(self, direction, offsets, **kwargs):
    match = match_of(direction)
    bars = [bar(match, i * 60, row) for i, row in enumerate(offsets)]
    rule = ltf_choch.buy_choch if direction == "BUY" else ltf_choch.sell_choch
    return match, rule(bars, tap_ts=0, stop=float(match.go_invalidation_price), near=4.0, far=6.0, **kwargs)

  def test_entry_on_the_close_through_the_post_tap_swing(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        match, verdict = self.verdict(direction, CHOCH)
        self.assertEqual((verdict.outcome, verdict.bar_ts), (ltf_choch.ENTERED, 8 * 60))
        self.assertAlmostEqual(verdict.swing, price(match, 5.0))
        self.assertAlmostEqual(verdict.close, price(match, 5.6))

  def test_a_break_past_the_window_is_not_chased(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CHOCH_PAST_THE_WINDOW)[1].outcome, ltf_choch.OUTSIDE_WINDOW)

  def test_a_close_beyond_s_kills_the_zone_even_if_a_break_follows(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CLOSE_BEYOND_S + CHOCH[4:])[1].outcome, ltf_choch.ZONE_FAILED)

  def test_a_weak_body_or_a_wick_is_not_a_change_of_character(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        weak = SLIDE + [(5.2, 5.7, 4.5, 5.4)]   # body 0.2 of a 1.2 range
        wick = SLIDE + [(4.4, 5.7, 4.3, 4.9)]   # trades through the swing, closes under it
        for rows in (weak, wick, SLIDE):
          self.assertEqual(self.verdict(direction, rows)[1].outcome, ltf_choch.WAITING)

  def test_a_break_before_price_reached_the_window_does_not_count(self):
    above = [(12.0, 12.2, 11.0, 11.2), (11.2, 11.3, 9.5, 9.7), (9.7, 9.8, 8.0, 8.2), (8.2, 9.0, 8.1, 8.5), (8.5, 8.6, 7.9, 8.3), (8.3, 8.6, 8.0, 8.4), (8.4, 10.0, 8.3, 9.9)]
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, above)[1].outcome, ltf_choch.WAITING)

  def test_an_old_trigger_is_not_traded_late(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CHOCH, live_from=9 * 60)[1].outcome, ltf_choch.WAITING)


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

  async def run_after(self, direction, rows, *, clock=None, quote_offset=None, client=None):
    """One worker pass right after the last of ``rows`` closed."""
    client = client or fake_aioredis.FakeRedis(decode_responses=True)
    match = match_of(direction)
    created = TAPS[direction]["payload"]["created_at"]
    clock = clock or created + 60 * len(rows) + 2

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    if await load_setup(client, match.match_id) is None:
      await GoOpportunityPolicy._store_match(client, match, created + 330)
      await GoOpportunityPolicy._advance_setup(client, match)
    for i, offsets in enumerate(rows):
      b = bar(match, created + i * 60, offsets)
      await client.zadd("bars:XAU:M1", {json.dumps({"t": b.t, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": 1}): b.t})
    await client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": []}))
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": 10000.0, "updated_at": time.time(), "group_ids": [], "ready": True}))
    last = price(match, rows[-1][3] if quote_offset is None else quote_offset)
    bid, ask = (last - 0.2, last) if direction == "BUY" else (last, last + 0.2)
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans, match, client

  async def outcome_count(self, client, match, outcome):
    strategy = ltf_choch.catalog_id(match)
    return await client.hget("auto_trade:metrics:XAU:sd_entry", f"outcome={outcome}:strategy={strategy}")

  async def test_entry_is_one_market_order_with_a_60_pip_stop(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, CHOCH)
        self.assertIsNotNone(plan_id)
        plan = plans[0]
        fill = price(match, 5.6)
        sign = 1 if direction == "BUY" else -1
        self.assertEqual(plan["entry"]["type"], "market")
        self.assertAlmostEqual(float(plan["entry"]["order_price"]), fill, places=2)
        self.assertAlmostEqual(float(plan["targets"][0]["price"]), fill + sign * 6.0, places=2)
        self.assertLessEqual(len(plan["entry"].get("legs") or []), 1)
        self.assertFalse(plan.get("risk_leg"))
        self.assertAlmostEqual(float(plan["stop"]["price"]), fill - sign * 6.0, places=2)
        self.assertGreaterEqual(sign * (float(match.go_invalidation_price) - float(plan["stop"]["price"])), -1e-9, "the stop is at or beyond S")
        self.assertEqual(plan["provenance"]["confirmation_source"], "ltf_choch_m1")
        admission = self.snapshots[-1]["admission"]
        self.assertEqual(admission["sd_ltf"], "M1")
        self.assertAlmostEqual(admission["sd_fill"], fill, places=2)
        self.assertAlmostEqual(admission["sd_broken_swing"], price(match, 5.0), places=2)
        self.assertAlmostEqual(admission["sd_structural_stop"], float(match.go_invalidation_price))
        self.assertEqual(await self.outcome_count(client, match, ltf_choch.ENTERED), "1")
        self.assertIsNotNone(await client.hget("auto_trade:metrics:XAU", "sd_wait_seconds"))

  async def test_the_card_names_the_confirmation(self):
    from app.autotrade import setup_card

    plan_id, _, match, client = await self.run_after("BUY", CHOCH)
    self.assertIsNotNone(plan_id)
    confirmation = await setup_card.published_plan_confirmation(client, match.match_id)
    self.assertEqual(confirmation, "LTF CHoCH M1")
    self.assertIn("Confirmation: <b>LTF CHoCH M1</b>", setup_card.format_plan_published_root_card(match, confirmation=confirmation))
    self.assertNotIn("Confirmation:", setup_card.format_plan_published_root_card(match))

  async def test_the_touch_alone_never_enters(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, SLIDE)
        self.assertIsNone(plan_id)
        self.assertEqual(plans, [])
        self.assertNotIn((await load_setup(client, match.match_id)).state, ("expired", "invalidated"))

  async def test_the_next_cycle_enters_when_the_break_closes(self):
    plan_id, _, match, client = await self.run_after("BUY", SLIDE)
    self.assertIsNone(plan_id)
    plan_id, plans, _, _ = await self.run_after("BUY", CHOCH, client=client)
    self.assertIsNotNone(plan_id)
    self.assertEqual(len(plans), 1)

  async def test_the_terminal_outcomes(self):
    cases = (
      (CHOCH_PAST_THE_WINDOW, None, ltf_choch.OUTSIDE_WINDOW, "invalidated"),
      (CLOSE_BEYOND_S, None, ltf_choch.ZONE_FAILED, "invalidated"),
      (SLIDE, 300 + 3600 + 1, ltf_choch.EXPIRED_NO_CHOCH, "expired"),
    )
    for direction in DIRECTIONS:
      for rows, after, outcome, state in cases:
        with self.subTest(direction=direction, outcome=outcome):
          clock = None if after is None else TAPS[direction]["payload"]["created_at"] + after
          plan_id, plans, match, client = await self.run_after(direction, rows, clock=clock)
          self.assertIsNone(plan_id)
          self.assertEqual(plans, [])
          self.assertEqual((await load_setup(client, match.match_id)).state, state)
          self.assertEqual(await self.outcome_count(client, match, outcome), "1")

  async def test_a_quote_that_already_left_the_window_is_not_chased(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, CHOCH, quote_offset=6.5)
        self.assertIsNone(plan_id)
        self.assertEqual(await self.outcome_count(client, match, ltf_choch.OUTSIDE_WINDOW), "1")


if __name__ == "__main__":
  unittest.main()
