"""PR-SD1/SD1b: Supply/Demand enter on a lower-timeframe change of character out of the tapped zone, stop anchored to that reaction (``execution.ltf_choch_entry``).

Run from ``algo-bot``:  ``python -m unittest tests.test_sd1_ltf_choch``.

The two opportunities are real tap envelopes of the Go engine (tests/fixtures/sd1_tap_xau.json). The M1 bars after the tap are synthetic, written as offsets from the
zone's DISTAL edge in dollars (XAU: 10 pips) toward the proximal edge, so one BUY script and its mirror prove both directions. The admission cases run the production adapter, ``worker._publish_trade_plan_v8``,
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

# (open, high, low, close) of the M1 bars from the tap on, in dollars inside the zone from its distal edge. Price slides into the zone, makes its reaction low at bar 3
# (+2.0), a swing high at bar 5 (+4.0) and bar 8 closes through it at +4.6 with a full body. Stop distance: 60 pips = $6.
SLIDE = [(7.6, 7.7, 6.4, 6.6), (6.6, 6.7, 4.8, 5.0), (5.0, 5.0, 3.1, 3.3), (3.3, 3.3, 2.0, 2.2), (2.2, 2.6, 2.1, 2.5),
         (2.5, 4.0, 2.4, 3.6), (3.6, 3.7, 2.8, 3.0), (3.0, 3.5, 2.8, 3.1)]
CHOCH = SLIDE + [(3.1, 4.7, 3.0, 4.6)]
CHOCH_FAR = SLIDE + [(3.1, 8.1, 3.0, 8.0)]                                                        # 6.66 from S_ltf: the stop does not fit at the market
WICK_BEYOND_THE_ZONE = CHOCH[:3] + [(3.3, 3.3, -2.5, 2.2)] + CHOCH[4:]                             # closes back inside, the low does not
REACTION_ABOVE_THE_ZONE = [tuple(v + 12.0 for v in row) for row in CHOCH]                          # both zones are narrower than 14
CLOSE_BEYOND_THE_ZONE = SLIDE[:3] + [(3.3, 3.3, -2.2, -2.0)]


def match_of(direction):
  raw = TAPS[direction]
  return go.build_strategy_match(parse(copy.deepcopy(raw)), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=raw["payload"]["created_at"] + 330)


def zone_of(match):
  """(proximal, distal) of the tapped zone."""
  edges = (float(match.entry_high), float(match.entry_low))
  return edges if match.direction == "BUY" else edges[::-1]


def price(match, offset):
  sign = 1 if match.direction == "BUY" else -1
  return round(zone_of(match)[1] + sign * offset, 2)


def bar(match, t, offsets):
  open_, high, low, close = (price(match, v) for v in offsets)
  if match.direction == "SELL":
    high, low = low, high
  return ltf_choch.Bar(t, open_, high, low, close)


class SettingsTests(unittest.TestCase):
  def test_the_shipped_configuration(self):
    xau, eurusd = instrument_geometry.instrument_runtime("XAU"), instrument_geometry.instrument_runtime("EURUSD")
    settings = ltf_choch.entry_settings(xau)
    self.assertEqual(settings.enabled_strategies, ("supply", "demand"))
    self.assertEqual(ltf_choch.stop_pips_of(xau, settings), 60.0)
    self.assertEqual(ltf_choch.stop_pips_of(eurusd, settings), 20.0)   # FX has no fixed stop: its stop envelope maximum
    for strategy in settings.enabled_strategies:
      noise = ltf_choch.noise_of(xau, strategy, settings, pip=0.1)
      self.assertEqual((noise.atr_multiple, noise.atr_length), (0.5, 14))
      self.assertAlmostEqual(noise.spread_floor, 0.1)   # 1.0 x the calibrated 1.0 pip
      self.assertEqual(ltf_choch.noise_of(eurusd, strategy, settings, pip=0.0001).spread_floor, 0.0)

  def test_the_buffer_is_the_atr_multiple_floored_at_the_spread(self):
    bars = [ltf_choch.Bar(i * 60, 10.0, 11.0, 9.0, 10.0) for i in range(3)]
    self.assertEqual(ltf_choch._buffers(bars, ltf_choch.Noise(0.5, 14, 0.1)), [1.0, 1.0, 1.0])
    self.assertEqual(ltf_choch._buffers(bars, ltf_choch.Noise(0.5, 14, 3.0)), [3.0, 3.0, 3.0])

  def test_bad_values_fail_closed(self):
    for section in (
      {"stop_pips": 0}, {"stop_pips": "60"}, {"buffer_spread_multiple": -1}, {"ltf_for": {"M5": "M15"}}, {"pivot_bars": 0},
      {"min_body_fraction": 1.5}, {"enabled_strategies": "supply"}, {"window_far_pips": 60}, "on",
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
  """The pure rule, BUY and its SELL mirror, with a fixed $0.5 buffer."""

  def verdict(self, direction, offsets, **kwargs):
    match = match_of(direction)
    bars = [bar(match, i * 60, row) for i, row in enumerate(offsets)]
    rule = ltf_choch.buy_choch if direction == "BUY" else ltf_choch.sell_choch
    proximal, distal = zone_of(match)
    return match, rule(bars, tap_ts=0, proximal=proximal, distal=distal, noise=ltf_choch.Noise(0.0, 14, 0.5), **kwargs)

  def test_entry_on_the_close_through_the_post_tap_swing(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        match, verdict = self.verdict(direction, CHOCH)
        self.assertEqual((verdict.outcome, verdict.bar_ts), (ltf_choch.ENTERED, 8 * 60))
        self.assertAlmostEqual(verdict.swing, price(match, 4.0))
        self.assertAlmostEqual(verdict.close, price(match, 4.6))
        self.assertAlmostEqual(verdict.reaction, price(match, 2.0))
        self.assertAlmostEqual(verdict.ltf_stop, price(match, 1.5))

  def test_the_limit_sits_one_stop_from_s_ltf_rounded_toward_it(self):
    self.assertEqual(ltf_choch.limit_price_of(4461.6244, buy=True, stop_distance=6.0, digits=2), 4467.62)
    self.assertEqual(ltf_choch.limit_price_of(4366.1456, buy=False, stop_distance=6.0, digits=2), 4360.15)
    self.assertEqual(ltf_choch.limit_price_of(1.1000, buy=True, stop_distance=0.002, digits=5), 1.102)

  def test_the_reaction_must_lie_inside_the_zone(self):
    for direction in DIRECTIONS:
      for rows in (WICK_BEYOND_THE_ZONE, REACTION_ABOVE_THE_ZONE):
        with self.subTest(direction=direction, rows=rows[3]):
          self.assertEqual(self.verdict(direction, rows)[1].outcome, ltf_choch.OUTSIDE_ZONE)

  def test_a_close_beyond_the_distal_edge_kills_the_zone_even_if_a_break_follows(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CLOSE_BEYOND_THE_ZONE + CHOCH[4:])[1].outcome, ltf_choch.ZONE_FAILED)

  def test_a_weak_body_or_a_wick_is_not_a_change_of_character(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        weak = SLIDE + [(4.2, 4.7, 3.0, 4.4)]   # body 0.2 of a 1.7 range
        wick = SLIDE + [(3.1, 4.7, 3.0, 3.8)]   # trades through the swing, closes under it
        for rows in (weak, wick, SLIDE):
          self.assertEqual(self.verdict(direction, rows)[1].outcome, ltf_choch.WAITING)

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

  async def test_entry_within_the_stop_is_one_market_order_with_a_60_pip_stop(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, CHOCH)
        self.assertIsNotNone(plan_id)
        plan = plans[0]
        fill = price(match, 4.6)
        sign = 1 if direction == "BUY" else -1
        self.assertEqual(plan["entry"]["type"], "market")
        self.assertAlmostEqual(float(plan["entry"]["order_price"]), fill, places=2)
        self.assertAlmostEqual(float(plan["targets"][0]["price"]), fill + sign * 6.0, places=2)
        self.assertLessEqual(len(plan["entry"].get("legs") or []), 1)
        self.assertFalse(plan.get("risk_leg"))
        self.assertAlmostEqual(float(plan["stop"]["price"]), fill - sign * 6.0, places=2)
        self.assertEqual(plan["provenance"]["confirmation_source"], "ltf_choch_m1")
        admission = self.snapshots[-1]["admission"]
        self.assertEqual(admission["sd_ltf"], "M1")
        self.assertAlmostEqual(admission["sd_entry_price"], fill, places=2)
        self.assertAlmostEqual(admission["sd_broken_swing"], price(match, 4.0), places=2)
        self.assertAlmostEqual(admission["sd_reaction_extreme"], price(match, 2.0), places=2)
        self.assertAlmostEqual(admission["sd_buffer"], 0.656, places=2)   # 0.5 x the M1 ATR at the CHoCH bar
        self.assertAlmostEqual(admission["sd_ltf_stop"], price(match, 2.0) - sign * 0.656, places=2)
        self.assertEqual((admission["sd_zone_proximal"], admission["sd_zone_distal"]), zone_of(match))
        self.assertGreaterEqual(sign * (admission["sd_ltf_stop"] - float(plan["stop"]["price"])), -1e-9, "the stop is at or beyond S_ltf")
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
      (WICK_BEYOND_THE_ZONE, None, ltf_choch.OUTSIDE_ZONE, "invalidated"),
      (CLOSE_BEYOND_THE_ZONE, None, ltf_choch.ZONE_FAILED, "invalidated"),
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

  async def test_a_stop_that_does_not_fit_at_the_market_becomes_a_limit_at_the_better_price(self):
    for direction in DIRECTIONS:
      # the CHoCH closes too far from its reaction, or it fits and the quote has run since
      for rows, quote_offset in ((CHOCH_FAR, None), (CHOCH, 7.6)):
        with self.subTest(direction=direction, quote_offset=quote_offset):
          plan_id, plans, match, client = await self.run_after(direction, rows, quote_offset=quote_offset)
          self.assertIsNotNone(plan_id)
          plan, admission = plans[0], self.snapshots[-1]["admission"]
          sign = 1 if direction == "BUY" else -1
          limit, stop = float(plan["entry"]["order_price"]), float(plan["stop"]["price"])
          self.assertEqual(plan["entry"]["type"], "single_limit")
          self.assertEqual(limit, ltf_choch.limit_price_of(admission["sd_ltf_stop"], buy=direction == "BUY", stop_distance=6.0, digits=2))
          self.assertAlmostEqual(stop, limit - sign * 6.0, places=2)
          self.assertGreaterEqual(sign * (admission["sd_ltf_stop"] - stop), -1e-9, "the stop is at or beyond S_ltf")
          self.assertGreater(sign * (price(match, rows[-1][3] if quote_offset is None else quote_offset) - limit), 0, "a better price than the market")
          self.assertAlmostEqual(float(plan["targets"][0]["price"]), limit + sign * 6.0, places=2)
          self.assertEqual(int(plan["entry"]["expires_at"]), admission["sd_tap_ts"] + 300 + 3600, "withdrawn when the tap's window ends")
          self.assertLessEqual(len(plan["entry"].get("legs") or []), 1)
          self.assertFalse(plan.get("risk_leg"))
          self.assertEqual((admission["sd_entry_type"], admission["sd_entry_price"]), ("limit", limit))
          self.assertEqual(await self.outcome_count(client, match, ltf_choch.LIMIT_PLACED), "1")

  async def test_the_arbitration_view_matches_the_trigger(self):
    inst = instrument_geometry.instrument_runtime("XAU")
    for direction in DIRECTIONS:
      for rows, expected in ((CHOCH, True), (CHOCH_FAR, True), (SLIDE, False)):
        with self.subTest(direction=direction, rows=rows[-1]):
          match = match_of(direction)
          created = TAPS[direction]["payload"]["created_at"]
          clock = created + 60 * len(rows) + 2
          client = fake_aioredis.FakeRedis(decode_responses=True)
          for i, offsets in enumerate(rows):
            b = bar(match, created + i * 60, offsets)
            await client.zadd("bars:XAU:M1", {json.dumps({"t": b.t, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": 1}): b.t})

          class PinnedDatetime:
            @staticmethod
            def now(tz=None):
              return datetime.datetime.fromtimestamp(clock, tz)

          last = price(match, rows[-1][3])
          spot = AutoTradeSpot(price=last, ts=clock, fresh=True, bid=last, ask=last)
          with mock.patch.object(worker, "datetime", PinnedDatetime):
            self.assertIs(await worker._ltf_entry_executable(client, match, spot, "XAU", inst), expected)


if __name__ == "__main__":
  unittest.main()
