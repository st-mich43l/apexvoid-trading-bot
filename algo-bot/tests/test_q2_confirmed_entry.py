"""PR-Q2: the confirmed entry, per strategy and symbol (``execution.confirmed_entry``).

Run from ``algo-bot``:  ``python -m unittest tests.test_q2_confirmed_entry``.

The two opportunities are real XAU envelopes of the Go engine (tests/fixtures/q2_tap_xau.json). The M1 bars after the tap are synthetic, written as offsets from the zone's
far edge in dollars (XAU: 10 pips) toward the near edge, so one BUY script and its mirror prove both directions; the M5 bars are aggregated from them. The admission cases run
the production adapter, ``worker._publish_trade_plan_v8``, execution policy and plan builder against an in-memory Redis; only the news calendar, the Postgres write, the
variant table and the worker's wall clock are replaced.
"""
from __future__ import annotations

import contextlib
import copy
import dataclasses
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

from app.analysis_client.provenance import CATALOG_TAG, GO_ORIGIN_TAG  # noqa: E402
from app.autotrade import confirmed_entry as ce  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade.execution_confirmation import confirmation_policy_for  # noqa: E402
from app.autotrade.go_containment import STRUCTURE_TIMEFRAME_TAG  # noqa: E402
from app.autotrade.reaction_freshness import confirmation_close_ts  # noqa: E402
from app.core import instrument_geometry  # noqa: E402
from app.core.config import runtime_config  # noqa: E402
from tests.test_tl_live2_single_price import parse  # noqa: E402
from tests import q2b_support  # noqa: E402


def setUpModule():
  # PR-SL60b: this module's subject is the confirmed entry; its taps are case-b setups whose ladder rests far behind the quote, which the pack's case-b limits would refuse.
  q2b_support.lift_case_b_limits()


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

with open(os.path.join(os.path.dirname(__file__), "fixtures", "q2_tap_xau.json"), encoding="utf-8") as handle:
  TAPS = json.load(handle)
DIRECTIONS = ("BUY", "SELL")
ZONES = ("supply", "demand")

# (open, high, low, close) of the M1 bars from the tap on, in dollars inside the zone from its far edge. Price slides into the zone, makes its reaction low at bar 3
# (+2.0), a swing high at bar 5 (+4.0) and bar 8 closes through it at +4.6 with a full body. Stop distance: 60 pips = $6.
SLIDE = [(7.6, 7.7, 6.4, 6.6), (6.6, 6.7, 4.8, 5.0), (5.0, 5.0, 3.1, 3.3), (3.3, 3.3, 2.0, 2.2), (2.2, 2.6, 2.1, 2.5),
         (2.5, 4.0, 2.4, 3.6), (3.6, 3.7, 2.8, 3.0), (3.0, 3.5, 2.8, 3.1)]
CHOCH = SLIDE + [(3.1, 4.7, 3.0, 4.6)]
CHOCH_FAR = SLIDE + [(3.1, 8.1, 3.0, 8.0)]                                                        # 6.66 from S_ltf: the stop does not fit at the market
WICK_BEYOND_THE_ZONE = CHOCH[:3] + [(3.3, 3.3, -2.5, 2.2)] + CHOCH[4:]                             # closes back inside, the low does not
REACTION_ABOVE_THE_ZONE = [tuple(v + 12.0 for v in row) for row in CHOCH]                          # both zones are narrower than 14
CLOSE_BEYOND_THE_ZONE = SLIDE[:3] + [(3.3, 3.3, -4.5, -4.0), (-4.0, -3.9, -4.2, -4.1)]                        # past both published invalidations


def table(variant):
  return {strategy: {"XAU": variant} for strategy in ZONES}


def configured(variant):
  """``execution.confirmed_entry`` listing the two zone strategies on XAU; None leaves the loaded configuration alone."""
  return contextlib.nullcontext() if variant is None else mock.patch.object(ce, "settings_of", lambda cfg: table(variant))


def match_of(direction, frame="M5"):
  """The adapter's match, read as an M5-structure setup (the captured zones are M15; the frame decides which closed bar is the tap)."""
  raw = TAPS[direction]
  match = go.build_strategy_match(parse(copy.deepcopy(raw)), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=raw["payload"]["created_at"] + 330)
  tags = tuple(STRUCTURE_TIMEFRAME_TAG + frame if t.startswith(STRUCTURE_TIMEFRAME_TAG) else t for t in match.tags)
  return dataclasses.replace(match, tags=tags, structure_timeframe=frame)


def zone_of(match):
  """(near, far) edges of the published band."""
  edges = (float(match.entry_high), float(match.entry_low))
  return edges if match.direction == "BUY" else edges[::-1]


def price(match, offset):
  sign = 1 if match.direction == "BUY" else -1
  return round(zone_of(match)[1] + sign * offset, 2)


def bar(match, t, offsets):
  open_, high, low, close = (price(match, v) for v in offsets)
  if match.direction == "SELL":
    high, low = low, high
  return ce.Bar(t, open_, high, low, close)


async def add_bars(client, match, created, rows):
  bars = [bar(match, created + i * 60, offsets) for i, offsets in enumerate(rows)]
  for b in bars:
    await client.zadd("bars:XAU:M1", {json.dumps({"t": b.t, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "v": 1}): b.t})
  for timeframe, size in (("M5", 5), ("M15", 15)):
    for i in range(0, len(bars), size):
      group = bars[i:i + size]
      row = {"t": group[0].t, "o": group[0].o, "h": max(b.h for b in group), "l": min(b.l for b in group), "c": group[-1].c, "v": len(group)}
      await client.zadd(f"bars:XAU:{timeframe}", {json.dumps(row): group[0].t})


class SettingsTests(unittest.TestCase):
  def test_nothing_listed_means_nothing_changes(self):
    self.assertEqual(ce.parse_confirmed_entry(None), {})
    for direction in DIRECTIONS:
      match = match_of(direction)
      with mock.patch.object(ce, "settings_of", lambda cfg: {}):
        self.assertEqual(ce.variant_of(match, None), ce.V0)
        self.assertFalse(confirmation_policy_for(match).m1_required_on_retest and ce.uses_choch(match, None))

  def test_bad_values_fail_closed(self):
    for section in ({"range_scalp": {"XAU": "v2"}}, {"trendline": {"XAU": "v2"}}, {"supply": {"XAU": "v9"}}, {"supply": "v2"}, "on"):
      with self.subTest(section=section), self.assertRaises(ce.ConfirmedEntryConfigError):
        ce.parse_confirmed_entry(section)
    for section in ({"supply": {"XAU": "0.1"}}, {"supply": {"XAU": True}}, "on"):
      with self.subTest(section=section), self.assertRaises(ce.ConfirmedEntryConfigError):
        ce.parse_baseline(section)

  def test_only_listed_go_setups_on_their_symbol_are_routed(self):
    match = match_of("BUY")
    with configured(ce.V2):
      self.assertEqual(ce.variant_of(match, None), ce.V2)
      scalp = dataclasses.replace(match, tags=tuple(CATALOG_TAG + "range_scalp" if t.startswith(CATALOG_TAG) else t for t in match.tags))
      manual = dataclasses.replace(match, tags=tuple(t for t in match.tags if t != GO_ORIGIN_TAG))
      fx = dataclasses.replace(match, symbol="EURUSD")
      for other in (scalp, manual, fx):
        self.assertEqual(ce.variant_of(other, None), ce.V0)
      self.assertEqual(
        (confirmation_policy_for(match).m1_required_on_retest, confirmation_policy_for(match).allow_same_cycle_publish), (True, False),
      )

  def test_every_strategy_has_a_stop_and_a_noise_buffer_on_every_symbol(self):
    for symbol in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      inst = instrument_geometry.instrument_runtime(symbol)
      bounds = ce.stop_bounds(inst)
      self.assertEqual(bounds.fixed, 60.0 if symbol == "XAU" else None)
      for strategy in ce.STRATEGIES:
        with self.subTest(symbol=symbol, strategy=strategy):
          self.assertGreater(ce.noise_of(inst, strategy, pip=inst.units.pip_size).atr_multiple, 0)

  def test_the_buffer_is_the_atr_multiple_floored_at_the_spread(self):
    bars = [ce.Bar(i * 60, 10.0, 11.0, 9.0, 10.0) for i in range(3)]
    self.assertEqual(ce._buffers(bars, ce.Noise(0.5, 14, 0.1)), [1.0, 1.0, 1.0])
    self.assertEqual(ce._buffers(bars, ce.Noise(0.5, 14, 3.0)), [3.0, 3.0, 3.0])

class ChochRuleTests(unittest.TestCase):
  """The pure rule, BUY and its SELL mirror, with a fixed $0.5 buffer."""

  def verdict(self, direction, offsets, **kwargs):
    match = match_of(direction)
    bars = [bar(match, i * 60, row) for i, row in enumerate(offsets)]
    near, far = zone_of(match)
    kwargs.setdefault("invalidation", far)
    return match, ce.scan(bars, buy=direction == "BUY", tap_ts=0, near=near, far=far, noise=ce.Noise(0.0, 14, 0.5), **kwargs)

  def test_entry_on_the_close_through_the_post_tap_swing(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        match, verdict = self.verdict(direction, CHOCH)
        self.assertEqual((verdict.outcome, verdict.bar_ts), (ce.ENTERED, 8 * 60))
        self.assertAlmostEqual(verdict.swing, price(match, 4.0))
        self.assertAlmostEqual(verdict.close, price(match, 4.6))
        self.assertAlmostEqual(verdict.reaction, price(match, 2.0))
        self.assertAlmostEqual(verdict.ltf_stop, price(match, 1.5))

  def test_the_reaction_must_lie_inside_the_band(self):
    for direction in DIRECTIONS:
      for rows in (WICK_BEYOND_THE_ZONE, REACTION_ABOVE_THE_ZONE):
        with self.subTest(direction=direction, rows=rows[3]):
          self.assertEqual(self.verdict(direction, rows)[1].outcome, ce.OUTSIDE_SETUP)

  def test_a_level_strategy_may_wick_down_to_its_invalidation(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        match = match_of(direction)
        inside = self.verdict(direction, WICK_BEYOND_THE_ZONE, invalidation=price(match, -3.0), level=True)[1]
        self.assertEqual(inside.outcome, ce.ENTERED)
        beyond = self.verdict(direction, WICK_BEYOND_THE_ZONE, invalidation=price(match, -1.0), level=True)[1]
        self.assertEqual(beyond.outcome, ce.OUTSIDE_SETUP)

  def test_a_close_beyond_the_invalidation_fails_the_setup_even_if_a_break_follows(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CLOSE_BEYOND_THE_ZONE + CHOCH[4:])[1].outcome, ce.SETUP_FAILED)

  def test_a_weak_body_or_a_wick_is_not_a_change_of_character(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        weak = SLIDE + [(4.2, 4.7, 3.0, 4.4)]   # body 0.2 of a 1.7 range
        wick = SLIDE + [(3.1, 4.7, 3.0, 3.8)]   # trades through the swing, closes under it
        for rows in (weak, wick, SLIDE):
          self.assertEqual(self.verdict(direction, rows)[1].outcome, ce.WAITING)

  def test_an_old_trigger_is_not_traded_late(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        self.assertEqual(self.verdict(direction, CHOCH, live_from=9 * 60)[1].outcome, ce.WAITING)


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

  async def run_after(self, direction, rows, *, variant=ce.V2, clock=None, client=None, frame="M5"):
    """One worker pass right after the last of ``rows`` closed."""
    client = client or fake_aioredis.FakeRedis(decode_responses=True)
    match = match_of(direction, frame)
    created = TAPS[direction]["payload"]["created_at"]
    clock = clock or created + 60 * len(rows) + 2

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    with configured(variant):
      if await load_setup(client, match.match_id) is None:
        await GoOpportunityPolicy._store_match(client, match, created + 330)
        await GoOpportunityPolicy._advance_setup(client, match)
      await add_bars(client, match, created, rows)
      await client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": []}))
      for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
        await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": 10000.0, "updated_at": time.time(), "group_ids": [], "ready": True}))
      last = price(match, rows[-1][3])
      bid, ask = (last - 0.2, last) if direction == "BUY" else (last, last + 0.2)
      with mock.patch.object(worker, "datetime", PinnedDatetime):
        plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans, match, client

  async def outcome_count(self, client, match, outcome, variant=ce.V2):
    key = f"outcome={outcome}:strategy={ce.catalog_id(match)}:symbol=XAU:variant={variant}"
    return await client.hget("auto_trade:metrics:XAU:confirmed_entry", key)

  async def test_the_choch_is_one_market_order_with_a_60_pip_stop(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, CHOCH)
        self.assertIsNotNone(plan_id)
        plan = plans[0]
        fill = price(match, 4.6)
        sign = 1 if direction == "BUY" else -1
        self.assertEqual(plan["entry"]["type"], "market")
        self.assertAlmostEqual(float(plan["entry"]["order_price"]), fill, places=2)
        self.assertLessEqual(len(plan["entry"].get("legs") or []), 1)
        self.assertFalse(plan.get("risk_leg"))
        self.assertAlmostEqual(float(plan["stop"]["price"]), fill - sign * 6.0, places=2)
        self.assertAlmostEqual(float(plan["targets"][0]["price"]), fill + sign * 6.0, places=2)
        self.assertEqual(plan["provenance"]["confirmation_source"], "ltf_choch_m1")
        admission = self.snapshots[-1]["admission"]
        self.assertEqual((admission["ce_variant"], admission["ce_ltf"]), ("v2", "M1"))
        self.assertAlmostEqual(admission["ce_broken_swing"], price(match, 4.0), places=2)
        self.assertAlmostEqual(admission["ce_reaction_extreme"], price(match, 2.0), places=2)
        self.assertGreaterEqual(sign * (admission["ce_ltf_stop"] - float(plan["stop"]["price"])), -1e-9, "the stop is at or beyond S_ltf")
        self.assertEqual(await self.outcome_count(client, match, ce.ENTERED), "1")
        self.assertIsNotNone(await client.hget("auto_trade:metrics:XAU", ce.WAIT_METRIC))

  async def test_the_touch_alone_never_enters(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        plan_id, plans, match, client = await self.run_after(direction, SLIDE)
        self.assertIsNone(plan_id)
        self.assertEqual(plans, [])
        self.assertNotIn((await load_setup(client, match.match_id)).state, ("expired", "invalidated"))

  async def test_the_tap_is_a_closed_bar_of_the_structure_frame(self):
    plan_id, _, match, client = await self.run_after("BUY", CHOCH, frame="M15")   # the M15 bar is still open
    self.assertIsNone(plan_id)
    self.assertIsNone(await self.outcome_count(client, match, ce.ENTERED))

  async def test_a_setup_first_judged_late_does_not_reach_back_to_a_tap_outside_the_window(self):
    inst = instrument_geometry.instrument_runtime("XAU")
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        client = fake_aioredis.FakeRedis(decode_responses=True)
        match = match_of(direction)
        confirmed = confirmation_close_ts(match)
        await add_bars(client, match, confirmed + 3600, CHOCH)   # the first M5 bar closes five minutes past the 60-minute window
        with configured(ce.V2):
          step = await ce.advance(client, "XAU", match, ce.V2, inst, pip=0.1, quote=price(match, 4.6), now=confirmed + 3600 + 60 * len(CHOCH) + 2)
        self.assertEqual(step.outcome, ce.EXPIRED_NO_TAP)

  async def test_the_next_cycle_enters_when_the_break_closes(self):
    plan_id, _, _, client = await self.run_after("BUY", SLIDE)
    self.assertIsNone(plan_id)
    plan_id, plans, _, _ = await self.run_after("BUY", CHOCH, client=client)
    self.assertIsNotNone(plan_id)
    self.assertEqual(len(plans), 1)

  async def test_the_terminal_outcomes(self):
    cases = (
      (WICK_BEYOND_THE_ZONE, None, ce.OUTSIDE_SETUP, "invalidated"),
      (CLOSE_BEYOND_THE_ZONE, None, ce.SETUP_FAILED, "invalidated"),
      (CHOCH_FAR, None, ce.TOO_WIDE, "invalidated"),
      (SLIDE, 300 + 3600 + 1, ce.EXPIRED_NO_CHOCH, "expired"),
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

  async def test_listing_v0_publishes_the_same_plan_as_not_listing_anything(self):
    for direction in DIRECTIONS:
      with self.subTest(direction=direction):
        _, listed, _, _ = await self.run_after(direction, SLIDE, variant=ce.V0)
        with mock.patch.object(ce, "parse_confirmed_entry", lambda section: {}):
          _, unlisted, _, _ = await self.run_after(direction, SLIDE, variant=None)
        self.assertEqual(listed, unlisted)
        self.assertTrue(listed, "the touch alone publishes under v0")
        self.assertNotIn("ltf_choch", json.dumps(listed))

  async def test_the_card_names_the_confirmation(self):
    from app.autotrade import setup_card

    plan_id, _, match, client = await self.run_after("BUY", CHOCH)
    self.assertIsNotNone(plan_id)
    confirmation = await setup_card.published_plan_confirmation(client, match.match_id)
    self.assertEqual(confirmation, "LTF CHoCH M1")
    self.assertIn("Confirmation: <b>LTF CHoCH M1</b>", setup_card.format_plan_published_root_card(match, confirmation=confirmation))
    self.assertNotIn("Confirmation:", setup_card.format_plan_published_root_card(match))


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class ShippedRowTests(unittest.IsolatedAsyncioTestCase):
  """The CHoCH entry on a real FX setup (break_retest on EURUSD, from the PR-Q2 replay) with the row switched on in the test: the shipped configuration lists no row."""

  def setUp(self):
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "q2_choch_break_retest_eurusd.json")) as handle:
      self.case = json.load(handle)

    async def no_news(symbol, now):
      return None

    async def keep_snapshot(snapshot):
      return True

    patches = [mock.patch.object(worker, "_news_guard_hit", no_news), mock.patch.object(worker, "record_plan_snapshot", keep_snapshot)]
    for patch in patches:
      patch.start()
      self.addCleanup(patch.stop)

  async def publish_at(self, clock):
    raw, client = self.case["envelope"], fake_aioredis.FakeRedis(decode_responses=True)
    created = raw["payload"]["created_at"]
    match = go.build_strategy_match(parse(copy.deepcopy(raw)), profile=go.REVIEWED_SCOPES["break_retest"], now=created + 30)
    for timeframe, size in (("M1", 60), ("M5", 300), ("M15", 900)):
      for t, o, h, low, c, v in self.case["bars"][timeframe]:
        if t + size <= clock:
          await client.zadd(f"bars:EURUSD:{timeframe}", {json.dumps({"t": t, "o": o, "h": h, "l": low, "c": c, "v": v}): t})

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    await GoOpportunityPolicy._store_match(client, match, created + 30)
    await GoOpportunityPolicy._advance_setup(client, match)
    await client.set("analysis:zone_book:EURUSD", json.dumps({"symbol": "EURUSD", "generated_at": clock, "barriers": []}))
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": 10000.0, "updated_at": time.time(), "group_ids": [], "ready": True}))
    close = [row for row in self.case["bars"]["M1"] if row[0] + 60 <= clock][-1][4]
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      await _publish_trade_plan_v8(client, "EURUSD", AutoTradeSpot(price=close, ts=clock, fresh=True, bid=close, ask=close), match, regime=None, frames=None)
    return match, [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]

  async def test_the_shipped_configuration_lists_no_row(self):
    self.assertEqual(ce.settings_of(runtime_config), {})
    self.assertEqual(ce.baseline_of(runtime_config), {})
    match, plans = await self.publish_at(self.case["plan_at"])
    self.assertEqual(ce.variant_of(match, runtime_config), ce.V0)
    self.assertNotIn("ltf_choch", json.dumps(plans))

  async def test_break_retest_on_eurusd_enters_on_the_choch_and_not_before(self):
    with mock.patch.object(ce, "settings_of", lambda cfg: {"break_retest": {"EURUSD": ce.V2}}):
      match, plans = await self.publish_at(self.case["plan_at"])
      self.assertEqual(ce.variant_of(match, runtime_config), ce.V2)
      self.assertEqual(len(plans), 1)
      plan = plans[0]
      self.assertEqual((plan["entry"]["type"], plan["provenance"]["confirmation_source"]), ("market", "ltf_choch_m1"))
      self.assertAlmostEqual(float(plan["entry"]["order_price"]), 1.16292, places=5)
      self.assertAlmostEqual(float(plan["stop"]["price"]), 1.16172, places=5)
      _, early = await self.publish_at(self.case["plan_at"] - 60)
      self.assertEqual(early, [])


class GuardTests(unittest.IsolatedAsyncioTestCase):
  """The live guard on /recon: a report, per changed strategy x symbol, once it has 20 live trades and three weeks."""

  async def lines(self, client, settled, now, variant="v2"):
    baseline = {"supply": {"XAU": 0.05}}
    with mock.patch.object(ce, "settings_of", lambda cfg: {"supply": {"XAU": variant, "EURUSD": "v0"}}), mock.patch.object(ce, "baseline_of", lambda cfg: baseline):
      return await ce.guard_lines(client, None, settled, now=now)

  @unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
  async def test_it_waits_for_both_thresholds_then_reports(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)
    start = 1_800_000_000
    trade = {"symbol": "XAU", "strategy_id": "supply", "closed_at": start + 10, "net_r": 0.5}
    old = dict(trade, closed_at=start - 10, net_r=-9.0)
    self.assertIn("1 of 1", "\n".join(await self.lines(client, [], start)))
    self.assertIn("1 of 1", "\n".join(await self.lines(client, [trade] * 19, start + 30 * 86400)))
    self.assertIn("1 of 1", "\n".join(await self.lines(client, [trade] * 20, start + 20 * 86400)))
    text = "\n".join(await self.lines(client, [old] + [trade] * 20, start + 21 * 86400))
    self.assertIn("XAU supply v2: live +0.50R over 20 · V0 replay +0.05R", text)

  async def test_nothing_changed_prints_nothing(self):
    self.assertEqual(await self.lines(None, [], 0.0, variant="v0"), [])


if __name__ == "__main__":
  unittest.main()
