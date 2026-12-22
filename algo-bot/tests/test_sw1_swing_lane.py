"""PR-SW1: the HTF swing lane. Technical entry, stop and targets; 2% of equity at that stop; its own book beside the intraday one; a written analysis per stage.

Run from ``algo-bot``:  ``python -m unittest tests.test_sw1_swing_lane``.  The lane and exposure cases need an in-memory Redis whose Lua has ``cjson``.
The intraday trade the exposure cases publish is a real one (XAU, 8 Dec 2026, tests/fixtures), run through the production admission path.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.analysis_client.provenance import GO_ORIGIN_TAG  # noqa: E402
from app.autotrade import swing_cards, swing_lane, swing_narrative  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade.strategy_catalog import exposure_lane  # noqa: E402
from app.autotrade.strategy_match import StrategyMatch  # noqa: E402
from app.autotrade.swing_config import SwingConfigError, SwingSettings, parse_swing_settings  # noqa: E402
from app.runtime.instruments import EffectiveInstrumentError, _technical_targeting_table  # noqa: E402
from tests.swing_support import NOW, build, executor_cases, swing_context, swing_match  # noqa: E402
from tests.test_f1_reaction_freshness import BUY, SELL, inside_quote, match_of  # noqa: E402
from tests import q2b_support  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: F401
  import lupa  # noqa: F401
  HAVE_FAKEREDIS = True
except ImportError:  # pragma: no cover - environments without the test extras
  HAVE_FAKEREDIS = False

if HAVE_FAKEREDIS:
  from app.autotrade import worker
  from app.autotrade.active_exposure import load_active_exposures, swing_plan_ids
  from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
  from app.autotrade.group_exposure import load_symbol_exposure
  from app.autotrade.setup_lifecycle import load_setup
  from app.autotrade.worker import AutoTradeSpot, _publish_trade_plan_v8
  from app.core import instrument_geometry

FIXTURE = Path(__file__).resolve().parents[2] / "contracts" / "autotrade" / "htf-swing-plan.json"


def loss_at_stop(draft) -> float:
  """USD lost if every leg fills at its planned price and the stop is hit (0.01 lot = $0.10 a pip)."""
  plan = draft.plan
  prices = [float(price) for price in plan.entry.entry_prices()]
  ratios = [float(leg.volume_ratio) for leg in plan.entry.legs] or [1.0]
  return sum(abs(price - float(plan.stop.price)) / 0.1 * 10.0 * float(draft.lots) * ratio for price, ratio in zip(prices, ratios))


class SizingAndPlanTests(unittest.TestCase):
  def test_the_executor_fixture_is_what_the_planner_builds_today(self):
    self.assertEqual(json.loads(FIXTURE.read_text()), executor_cases(), "regenerate contracts/autotrade/htf-swing-plan.json from tests.swing_support")

  def test_two_percent_at_the_technical_stop_floored_never_more(self):
    for direction, bid, ask in (("BUY", 4007.8, 4008.0), ("SELL", 3998.0, 3998.2)):
      for stop_pips in (250.0, 400.0):
        for equity in (3_000.0, 10_000.0, 25_000.0):
          with self.subTest(direction=direction, stop_pips=stop_pips, equity=equity):
            draft = build(direction, bid=bid, ask=ask, equity=equity, stop_pips=stop_pips)
            self.assertEqual(draft.plan.sizing.mode, "risk")
            self.assertEqual((draft.plan.risk.risk_percent, draft.plan.risk.risk_multiplier), (Decimal("2.0"), Decimal("1.0")))
            self.assertIsNone(draft.plan.entry.risk_leg)
            self.assertEqual(draft.stop_pips, stop_pips)
            self.assertLessEqual(loss_at_stop(draft), equity * 0.02 + 1e-9)
            one_step_more = (float(draft.lots) + 0.01) * stop_pips * 10.0
            self.assertGreater(one_step_more, equity * 0.02)

  def test_too_little_equity_is_refused_and_unknown_equity_waits(self):
    with self.assertRaises(swing_lane.SwingPlanRejected) as small:
      build(bid=4007.8, ask=4008.0, equity=1_000.0, stop_pips=400.0)
    self.assertEqual((small.exception.reason_code, small.exception.wait), (swing_lane.VOLUME_BELOW_MIN, False))
    with self.assertRaises(swing_lane.SwingPlanRejected) as unknown:
      build(bid=4007.8, ask=4008.0, equity=None)
    self.assertEqual((unknown.exception.reason_code, unknown.exception.wait), (swing_lane.EQUITY_UNAVAILABLE, True))

  def test_the_entry_follows_where_the_quote_is(self):
    cases = (
      ("outside the zone", "BUY", 4007.8, 4008.0, "limit_ladder", [4006.0, 4003.0], ["limit", "limit"]),
      ("inside, midpoint still below", "BUY", 4004.8, 4005.0, "market_with_limit_scale", [4005.0, 4003.0], ["market", "limit"]),
      ("past the midpoint", "BUY", 4001.8, 4002.0, "market", [4002.0], []),
      ("outside the zone", "SELL", 3998.0, 3998.2, "limit_ladder", [4000.0, 4003.0], ["limit", "limit"]),
      ("inside, midpoint still above", "SELL", 4001.0, 4001.2, "market_with_limit_scale", [4001.0, 4003.0], ["market", "limit"]),
      ("past the midpoint", "SELL", 4004.0, 4004.2, "market", [4004.0], []),
    )
    for name, direction, bid, ask, kind, prices, orders in cases:
      with self.subTest(name, direction=direction):
        plan = build(direction, bid=bid, ask=ask).plan
        self.assertEqual(plan.entry.type, kind)
        self.assertEqual([float(price) for price in plan.entry.entry_prices()], prices)
        self.assertEqual([leg.order_type for leg in plan.entry.legs], orders)
        self.assertEqual([leg.volume_ratio for leg in plan.entry.legs], [Decimal("0.5")] * len(orders))
        worst = max(prices) if direction == "BUY" else min(prices)
        self.assertAlmostEqual(float(plan.entry.max_stop_distance), abs(worst - float(plan.stop.price)) + 1.0)
        self.assertIsNone(plan.entry.min_leg_spacing)

  def test_a_quote_beyond_the_zone_waits_and_beyond_the_stop_or_tp1_ends(self):
    for bid, ask, equity, reason, wait in (
      (3999.0, 3999.2, 10_000.0, swing_lane.QUOTE_BEYOND_ZONE, True),
      (3980.0, 3980.2, 10_000.0, "structure_invalidated_before_entry", False),
      (4100.0, 4100.2, 10_000.0, swing_lane.RAN_AWAY, False),
    ):
      with self.subTest(reason), self.assertRaises(swing_lane.SwingPlanRejected) as caught:
        build(bid=bid, ask=ask, equity=equity)
      self.assertEqual((caught.exception.reason_code, caught.exception.wait), (reason, wait))

  def test_the_targets_are_the_technical_ones_split_by_their_count(self):
    three = build(bid=4007.8, ask=4008.0, targets=3)
    self.assertEqual([float(t.close_ratio) for t in three.plan.targets], [0.5, 0.3, 0.2])
    self.assertEqual([float(t.price) for t in three.plan.targets], [t["price"] for t in swing_context(targets=3)["targets"]])
    self.assertEqual(three.plan.management.be_after_target_id, "TP1")
    two = build(bid=4007.8, ask=4008.0, targets=2)
    self.assertEqual([float(t.close_ratio) for t in two.plan.targets], [0.6, 0.4])
    one = build(bid=4007.8, ask=4008.0, targets=1)
    self.assertEqual([float(t.close_ratio) for t in one.plan.targets], [1.0])
    self.assertIsNone(one.plan.management.be_after_target_id)
    self.assertEqual([r for _, r, _, _ in three.targets_r], [1.2, 2.1, 3.4])

  def test_the_plan_never_moves_the_published_stop_and_says_it_is_a_swing(self):
    plan = build(bid=4007.8, ask=4008.0, stop_pips=400.0).plan
    self.assertEqual(float(plan.stop.price), swing_context(stop_pips=400.0)["stop"])
    self.assertEqual(plan.exposure_lane, "swing")
    self.assertEqual(exposure_lane(swing_lane.STRATEGY_NAME), "swing")
    self.assertEqual(plan.analysis.context_timeframes, ("D1", "H4", "M30"))


class ConfigTests(unittest.TestCase):
  def test_the_risk_percent_is_exactly_two(self):
    self.assertTrue(parse_swing_settings({"enabled": True, "risk_percent": 2.0}).enabled)
    self.assertEqual(parse_swing_settings(None), SwingSettings())
    for bad in (1.0, 2.5, "two", True, None):
      with self.subTest(risk=bad), self.assertRaises(SwingConfigError):
        parse_swing_settings({"enabled": True, "risk_percent": bad})
    with self.assertRaises(SwingConfigError):
      parse_swing_settings({"enabled": True, "risk_percent": 2.0, "risk_multiplier": 1.5})

  def test_bad_technical_targeting_fails_at_load(self):
    good = {"mode": "technical", "close_ratios": {"two_targets": [0.6, 0.4], "three_targets": [0.5, 0.3, 0.2]}, "breakeven_after_target": 1}
    self.assertEqual(_technical_targeting_table("XAU", {"htf_swing": good})["htf_swing"]["close_ratios"][3], (0.5, 0.3, 0.2))
    for change in (
      {"close_ratios": {"two_targets": [0.6, 0.5], "three_targets": [0.5, 0.3, 0.2]}},
      {"close_ratios": {"two_targets": [0.6, 0.4]}},
      {"breakeven_after_target": 2},
      {"target_r_multiples": [1, 2]},
    ):
      with self.subTest(change=change), self.assertRaises(EffectiveInstrumentError):
        _technical_targeting_table("XAU", {"htf_swing": {**good, **change}})


class NarrativeTests(unittest.TestCase):
  def test_every_stage_reads_as_written(self):
    ctx = swing_context("BUY")
    armed = swing_narrative.armed({**ctx, "stage": "armed", "targets": [{"label": "H4 swing"}], "invalidation": 3998.0}, 2)
    self.assertEqual(armed.splitlines()[:2], [
      "Analysis",
      "D1: Bullish structure (higher highs and higher lows). The last D1 break was through 4050.00; the protected low is 3961.00. "
      "Price is in the discount half of the D1 range (0.42), and the draw is the untaken level at 4091.00.",
    ])
    self.assertIn("H4: The pullback is approaching the fresh H4 demand at 3998.00–4006.00", armed)
    self.assertIn("Targets in view: H4 swing.", armed)
    self.assertEqual(
      swing_narrative.m30_setup(ctx, 2).split(" on ", 1)[0], "Price tapped the H4 demand",
    )
    self.assertTrue(swing_narrative.m30_setup(ctx, 2).endswith(
      "The turn swept sell-side liquidity at 3999.00. M30 broke structure above 4009.00, confirming the pullback ended. "
      "The M30 entry zone is 4000.00–4006.00. The stop is fixed at 3981.00, 250 pips from the worst fill. Waiting for M5 confirmation at the zone."
    ))
    self.assertEqual(swing_narrative.executed(ctx, 2, quality=0.71), "\n".join([
      "Analysis",
      "D1 bullish, H4 demand respected: price tapped 3982.00 and swept 3999.00. M30 broke structure above 4009.00, confirming the pullback ended. "
      "M5 confirmed in the zone with a CHoCH above 4007.00. The stop sits below the H4 demand and the M30 protected low, where the HTF thesis is invalid. "
      "The targets are the resting levels ahead: H4 swing; previous day extreme; D1 draw on liquidity.",
      "Quality: 0.71 (sweep ✓, M5 CHoCH ✓, discount 0.42)",
    ]))
    self.assertEqual(swing_narrative.closed(ctx, "ran_away", 2), "Price reached the first target without an entry, so the move left without us.")

  def test_a_missing_fact_drops_its_sentence_and_no_number_is_invented(self):
    for direction in ("BUY", "SELL"):
      ctx = swing_context(direction)
      del ctx["m30"]["swept_level"], ctx["m30"]["swept"], ctx["m5"]["confirmation"], ctx["stop"], ctx["d1"]["draw"]
      texts = [swing_narrative.armed(ctx, 2), swing_narrative.m30_setup(ctx, 2), swing_narrative.executed(ctx, 2)]
      self.assertNotIn("swept", texts[1])
      self.assertNotIn("The stop", texts[1] + texts[2])
      self.assertNotIn("M5 confirmed", texts[2])
      self.assertNotIn("draw is", texts[0])
      facts = json.dumps(ctx)
      for text in texts:
        for number in re.findall(r"\d{4}\.\d\d", text):
          self.assertIn(float(number), [float(n) for n in re.findall(r"\d{4}(?:\.\d+)?", facts)], text)
        self.assertNotRegex(text, r"\+\d+ pips")
    self.assertEqual(swing_narrative.result_line(120.4), "Result: 120 pips win")
    self.assertEqual(swing_narrative.result_line(-80.0), "Result: 80 pips loss")
    self.assertIsNone(swing_narrative.result_line(None))


ENGINE_PAYLOAD = Path(__file__).resolve().parents[2] / "contracts" / "analysis" / "examples" / "opportunity-htf-swing-payload.json"


def opportunity_envelope() -> dict:
  """What the Analysis Engine publishes for an executable swing: its own payload (written by the Go contract test) inside a real envelope's frame."""
  raw = copy.deepcopy(BUY["envelope"])
  raw["payload"] = json.loads(ENGINE_PAYLOAD.read_text())
  created = raw["payload"]["created_at"]
  raw.update(occurred_at=created, produced_at=created + 300)
  return raw


class AdapterTests(unittest.TestCase):
  def parse(self, raw):
    from app.analysis_client.models import parse_analysis_event

    return parse_analysis_event("analysis.opportunity.v1", json.dumps(raw))

  def adapt(self, raw):
    return go.build_strategy_match(self.parse(raw), profile=go.REVIEWED_SCOPES["htf_swing"], now=raw["payload"]["created_at"] + 330)

  def test_the_engines_swing_opportunity_becomes_a_swing_match_with_its_analysis(self):
    raw = opportunity_envelope()
    match = self.adapt(raw)
    self.assertTrue(swing_lane.is_swing_match(match))
    self.assertEqual(match.swing["stage"], "executable")
    self.assertEqual(match.structure_swing, match.swing["stop"])
    self.assertEqual((match.entry_low, match.entry_high), (match.swing["m30"]["zone_low"], match.swing["m30"]["zone_high"]))
    self.assertIn(GO_ORIGIN_TAG, match.tags)
    self.assertEqual(StrategyMatch.from_json(match.to_json()).swing, match.swing)
    self.assertNotIn("swing", json.loads(match_of(BUY).to_json()), "intraday matches serialize as before")

  def test_the_engines_analysis_writes_every_stage_and_builds_a_plan(self):
    match = self.adapt(opportunity_envelope())
    ctx = match.swing
    for text in (swing_narrative.armed(ctx, 2), swing_narrative.m30_setup(ctx, 2), swing_narrative.executed(ctx, 2)):
      self.assertTrue(text)
      self.assertNotIn("None", text)
    proximal = ctx["m30"]["zone_high"]
    draft = build(match=match, bid=proximal + 0.5, ask=proximal + 0.7, equity=50_000.0)
    self.assertEqual(float(draft.plan.stop.price), round(ctx["stop"], 2))
    self.assertEqual([float(t.price) for t in draft.plan.targets], [round(t["price"], 2) for t in ctx["targets"]])
    self.assertLessEqual(loss_at_stop(draft), 50_000.0 * 0.02 + 1e-9)

  def test_a_swing_context_on_the_wrong_strategy_or_stage_is_refused(self):
    for change, code in (("stage", "swing_stage_not_executable"), (None, "swing_context_mismatch")):
      raw = opportunity_envelope()
      if change is None:
        raw["payload"]["technical_context"]["swing"] = None
      else:
        raw["payload"]["technical_context"]["swing"]["stage"] = "m30_setup"
      with self.subTest(code), self.assertRaises(go.AdapterRejection) as caught:
        self.adapt(raw)
      self.assertEqual(caught.exception.code, code)


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class LaneTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.snapshots, self.cards = [], []

    async def keep_snapshot(snapshot):
      self.snapshots.append(snapshot)
      return True

    async def send(text, *, reply_to=None):
      self.cards.append((text, reply_to))
      return 1, len(self.cards)

    async def no_news(symbol, now):
      return None

    for patch in (
      mock.patch("app.persistence.store.record_plan_snapshot", keep_snapshot),
      mock.patch.object(worker, "record_plan_snapshot", keep_snapshot),
      mock.patch.object(worker, "_news_guard_hit", no_news),
      mock.patch.object(swing_cards, "_send", send),
      mock.patch.object(swing_cards, "_digits", lambda symbol: 2),
    ):
      patch.start()
      self.addCleanup(patch.stop)
    self.client = fake_aioredis.FakeRedis(decode_responses=True)
    self.now = int(time.time())

  def live(self, direction="BUY", *, match_id=None, confirmed_ago=120, **context) -> StrategyMatch:
    """A swing match whose times sit around the wall clock the lane reads."""
    from dataclasses import replace

    base = swing_match(direction, match_id=match_id, **context)
    swing = copy.deepcopy(base.swing)
    swing["m5"]["confirmation_time"] = self.now - confirmed_ago - 300
    swing["m5"]["touch_time"] = swing["m5"]["confirmation_time"] - 300
    swing["valid_until"] = self.now + 30_000
    return replace(
      base, swing=swing, issued_at=swing["m5"]["confirmation_time"], expires_at=swing["valid_until"],
      confirmation_bar_ts=str(swing["m5"]["confirmation_time"]), reaction_type="rejection", tags=(GO_ORIGIN_TAG, "go_strategy_confirmed"),
      thesis_id=f"thesis-{match_id or direction}",
    )

  async def seed(self, match, *, equity=10_000.0):
    await GoOpportunityPolicy._store_match(self.client, match, self.now)
    await GoOpportunityPolicy._advance_setup(self.client, match)
    await self.client.set("auto_trade:executor_snapshot:XAU", json.dumps(
      {"account_equity": equity, "updated_at": time.time(), "group_ids": [], "ready": True},
    ))

  async def run_lane(self, match, *, bid=4007.8, ask=4008.0):
    spot = AutoTradeSpot(price=(bid + ask) / 2, ts=self.now, fresh=True, bid=bid, ask=ask)
    return await swing_lane.handle_swing_matches(self.client, "XAU", spot, [match], now=self.now)

  async def plans(self) -> list[dict]:
    return [json.loads(fields["payload"]) for _id, fields in await self.client.xrange("execution:trade_plans")]

  async def metrics(self) -> dict:
    return await self.client.hgetall("auto_trade:metrics:XAU")

  async def test_an_executable_swing_is_published_once_with_its_card_and_snapshot(self):
    match = self.live()
    await self.seed(match)
    self.assertEqual(await self.run_lane(match), [f"v8:{match.match_id}"])
    self.assertEqual(await self.run_lane(match), [])
    plans = await self.plans()
    self.assertEqual(len(plans), 1)
    self.assertEqual((plans[0]["exposure_lane"], plans[0]["sizing"]["mode"], plans[0]["stop"]["price"]), ("swing", "risk", "3981.00"))
    self.assertEqual((await load_setup(self.client, match.match_id)).state, "plan_published")
    self.assertIn(f"v8:{match.match_id}", await swing_plan_ids(self.client))
    self.assertEqual(plans[0]["entry"]["expires_at"], match.swing["m5"]["confirmation_time"] + 300 + 3600, "F1: 60 minutes after the M5 close")
    admission = self.snapshots[-1]["admission"]
    self.assertEqual((admission["lane"], admission["d1_bias"], admission["risk_percent"], admission["stop_pips"]), ("swing", "bullish", 2.0, 250.0))
    self.assertIn("D1 bullish", admission["narrative"])
    trade_card = self.cards[-1][0]
    self.assertIn("HTF SWING: BUY EXECUTING</b> (risk 2%)", trade_card)
    self.assertIn("Stop: 3981.00 (technical, 250 pips from worst fill)", trade_card)
    self.assertIn("Close 50/30/20, BE after TP1", trade_card)
    self.assertEqual((await self.metrics())["swing:metric:published"], "1")

  async def test_one_swing_group_per_symbol_in_either_direction(self):
    first = self.live()
    await self.seed(first)
    await self.run_lane(first)
    second = self.live("SELL", match_id="htfswing-sell-2")
    await self.seed(second)
    self.assertEqual(await self.run_lane(second, bid=3998.0, ask=3998.2), [])
    self.assertEqual((await self.metrics())["swing:metric:refused"], "1")
    self.assertEqual(len(await self.plans()), 1)
    # The first closes: the slot frees and the waiting setup publishes.
    await self.client.set(f"execution:plan_runtime:v8:{first.match_id}", json.dumps({"Stage": "Closed", "GroupStage": "closed", "Direction": "BUY"}))
    self.assertEqual(await self.run_lane(second, bid=3998.0, ask=3998.2), [f"v8:{second.match_id}"])

  async def test_a_risk_free_group_no_longer_holds_the_slot(self):
    record = {"entry_expires_at": self.now}
    open_state = {"Stage": "FullyOpen", "Direction": "BUY", "CurrentStop": 3981, "GroupWeightedFillPrice": 4005, "HighestBookedTargetIndex": -1}
    self.assertTrue(swing_lane.group_is_active(record, open_state, now=self.now))
    self.assertTrue(swing_lane.group_is_active(record, {**open_state, "HighestBookedTargetIndex": 0}, now=self.now), "TP1 booked, stop not moved")
    self.assertFalse(swing_lane.group_is_active(record, {**open_state, "HighestBookedTargetIndex": 0, "CurrentStop": 4005.6}, now=self.now))

  async def test_an_old_confirmation_expires_reaction_stale_and_a_fresh_one_publishes(self):
    stale = self.live(confirmed_ago=3601)
    await self.seed(stale)
    self.assertEqual(await self.run_lane(stale), [])
    self.assertEqual((await load_setup(self.client, stale.match_id)).state, "expired")
    self.assertEqual(await self.plans(), [])
    fresh = self.live(match_id="htfswing-buy-attempt-2")
    await self.seed(fresh)
    self.assertEqual(await self.run_lane(fresh), [f"v8:{fresh.match_id}"])

  async def test_price_already_at_the_first_target_is_ran_away(self):
    match = self.live()
    await self.seed(match)
    self.assertEqual(await self.run_lane(match, bid=4100.0, ask=4100.2), [])
    self.assertEqual((await load_setup(self.client, match.match_id)).state, "expired")
    metrics = await self.client.hgetall("auto_trade:metrics:XAU:swing:metric:expired")
    self.assertEqual(metrics, {"reason=ran_away": "1"})

  async def test_the_disabled_lane_publishes_nothing(self):
    match = self.live()
    await self.seed(match)
    with mock.patch.object(swing_lane, "swing_settings", lambda cfg: SwingSettings(enabled=False)):
      self.assertEqual(await self.run_lane(match), [])
    self.assertEqual(await self.plans(), [])

  async def test_the_stage_document_posts_the_plan_card_then_threads_the_rest_and_counts_once(self):
    armed = {**swing_context(), "stage": "armed", "targets": [], "setup_id": None, "m30": None, "m5": None}
    setup = {**swing_context(), "stage": "m30_setup", "m5": None}
    events = [
      {"kind": "m5_touch", "key": "m5_touch||s|1", "at": 1},
      {"kind": "refused", "key": "refused|d1_no_bias|buy|1", "reason": "d1_no_bias", "at": 1},
    ]
    for stages in ([armed], [setup], [setup], [{**setup, "stage": "ended", "reason": "poi_failed", "ended_at": 5}]):
      await self.client.set(swing_cards.stages_key("XAU"), json.dumps({"symbol": "XAU", "generated_at": 1, "stages": stages, "events": events}))
      await swing_cards.process_swing_stages(self.client, "XAU")
    self.assertEqual([reply for _, reply in self.cards], [None, 1, 1])
    self.assertIn("HTF SWING PLAN: BUY</b> (not active yet)", self.cards[0][0])
    self.assertIn("Waiting for M5 confirmation", self.cards[1][0])
    self.assertIn("Price closed through the H4 zone", self.cards[2][0])
    metrics = await self.metrics()
    self.assertEqual(
      {name: metrics[f"swing:metric:{name}"] for name in ("armed", "m30_setup", "m5_touch", "refused", "expired")},
      {"armed": "1", "m30_setup": "1", "m5_touch": "1", "refused": "1", "expired": "1"},
    )


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class IntradayIsUnchangedTests(LaneTests):
  """An intraday trade's plan is identical with or without a live swing group, whatever its side or distance."""

  async def swing_open(self, direction, entry):
    """A published swing the executor reports open at ``entry``."""
    plan_id = f"v8:swing-{direction.lower()}"
    await swing_lane.remember_plan_id(self.client, plan_id)
    await self.client.set("execution:trade_plan_runtime_ids", plan_id)
    await self.client.set(f"execution:plan_runtime:{plan_id}", json.dumps({
      "PlanId": plan_id, "SetupId": "swing-setup", "Symbol": "XAU", "Direction": direction, "Stage": "FullyOpen", "GroupStage": "open",
      "RemainingVolume": 800, "TotalFilledVolume": 800, "GroupWeightedFillPrice": entry, "CurrentStop": entry - 25 if direction == "BUY" else entry + 25,
      "HighestBookedTargetIndex": -1,
    }))
    return plan_id

  async def intraday(self, trade, swing=None, *, forget=False):
    """The real trade, published 30 minutes after its confirmation, with ``swing`` = (direction, pips from the quote) live in the book."""
    import datetime

    self.client = fake_aioredis.FakeRedis(decode_responses=True)
    match = match_of(trade)
    clock = trade["envelope"]["payload"]["created_at"] + 300 + 1800

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    await GoOpportunityPolicy._store_match(self.client, match, clock)
    await GoOpportunityPolicy._advance_setup(self.client, match)
    await self.client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": []}))
    bid, ask = inside_quote(trade)
    group_ids = []
    if swing is not None:
      direction, pips = swing
      group_ids = [await self.swing_open(direction, round(ask + pips * 0.1, 2))]
      if forget:
        await self.client.delete("swing:plan_ids")
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await self.client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps(
        {"account_equity": 10000.0, "updated_at": time.time(), "group_ids": group_ids if pair == "XAU" else [], "ready": True},
      ))
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      await _publish_trade_plan_v8(
        self.client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None,
      )
    return await self.plans()

  async def test_same_and_opposite_side_inside_150_and_80_pips(self):
    for trade in (BUY, SELL):
      alone = await self.intraday(trade)
      self.assertEqual(len(alone), 1)
      for direction in ("BUY", "SELL"):
        for pips in (0.0, 50.0, 140.0, 400.0):
          with self.subTest(intraday=trade["direction"], swing=direction, pips=pips):
            self.assertEqual(await self.intraday(trade, (direction, pips)), alone)

  async def test_the_same_book_without_the_swing_mark_would_have_refused(self):
    for trade in (BUY, SELL):
      opposite = "SELL" if trade["direction"] == "BUY" else "BUY"
      self.assertEqual(await self.intraday(trade, (opposite, 50.0), forget=True), [], "the control: an ordinary group 50 pips away refuses")

  async def test_neither_exposure_reader_sees_the_swing(self):
    units = instrument_geometry.instrument_runtime("XAU").units
    policy = instrument_geometry.instrument_runtime("XAU").same_direction_policy
    await self.swing_open("BUY", 4005.0)
    await self.client.set("auto_trade:executor_snapshot:XAU", json.dumps(
      {"account_equity": 10000.0, "updated_at": time.time(), "group_ids": ["v8:swing-buy"], "ready": True},
    ))
    self.assertEqual(await load_active_exposures(self.client), [])
    exposure = await load_symbol_exposure(self.client, symbol="XAU", units=units, policy=policy)
    self.assertEqual((list(exposure.groups), list(exposure.unknown_reasons)), ([], []))


# The lane cases run once; the subclass only reuses their Redis and patch set-up.
for _name in [name for name in vars(LaneTests) if name.startswith("test_")]:
  setattr(IntradayIsUnchangedTests, _name, None)


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
