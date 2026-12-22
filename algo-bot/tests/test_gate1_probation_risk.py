"""GATE1: risk follows each strategy's settled expectancy; nothing is switched off.

Run from ``algo-bot``:  ``python -m unittest tests.test_gate1_probation_risk``.
The plan cases run the production adapter, execution policy, plan builder and ``worker._publish_trade_plan_v8`` on the real production envelopes of the F1
fixture, against an in-memory Redis (fakeredis + lupa); only the news calendar, the Postgres writes, the Telegram send and the worker's clock are replaced.
The database cases run against a real Postgres when ``ACC1_TEST_DSN`` is set (CI provides one).
"""
from __future__ import annotations

import copy
import dataclasses
import datetime
import json
import math
import os
import time
import types
import unittest
from decimal import Decimal
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import live_gate as gate  # noqa: E402
from app.autotrade import go_opportunity_policy as go  # noqa: E402
from app.autotrade import trade_plan_builder as builder  # noqa: E402
from app.autotrade.group_exposure import planned_lots  # noqa: E402
from app.autotrade.recon import DAY, last_roll  # noqa: E402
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

DSN = os.environ.get("ACC1_TEST_DSN")
with open(os.path.join(os.path.dirname(__file__), "fixtures", "f1_stale_fills_xau_2026-12-08.json"), encoding="utf-8") as handle:
  TRADES = json.load(handle)["trades"]
BUY = next(t for t in TRADES if t["strategy"] == "FVG" and t["direction"] == "BUY")
CFG = gate.TierSettings()
LEGACY = dataclasses.replace(CFG, confidence=1.0)  # the min_trades rule alone, as shipped on 16 Dec
NOW = 1_800_000_000  # a Tuesday in January 2027, 12:00 UTC-ish; only the roll arithmetic matters


def series(*values):
  return [(1000 + i, float(v)) for i, v in enumerate(values)]


def rows_for(strategy, symbol, values, *, start=1000):
  return [{"group_id": f"v8:{strategy}{i}", "symbol": symbol, "closed_at": start + i, "net_r": float(v), "strategy_id": strategy} for i, v in enumerate(values)]


class ConfigTests(unittest.TestCase):
  def test_the_shipped_configuration_parses_and_enforces(self):
    self.assertEqual(gate.tier_settings(), dataclasses.replace(CFG, probation_strategies=("demand", "flip_zone", "order_block")))  # the owner list of 16-17 Dec 2026
    self.assertEqual(gate.brake_settings(), gate.BrakeSettings(mode="enforce", r=-2.0, multiplier=0.5))

  def test_bad_values_fail_closed(self):
    bad_tiers = [
      {"window_trades": 10, "min_trades": 15}, {"window_trades": 30, "min_trades": 4}, {"probation_multiplier": 0}, {"probation_multiplier": 1.5},
      {"probation_multiplier": True}, {"mode": "shadow"}, {"recover_trades": 0}, {"recover_trades": 31}, {"window_trades": 30.5}, {"unknown": 1},
      {"min_expectancy_r": "0"},
    ]
    for section in bad_tiers:
      with self.subTest(section=section), self.assertRaises(gate.GateConfigError):
        gate.parse_tiers(section)
    for section in ({"r": 0}, {"r": 2.0}, {"multiplier": 0}, {"multiplier": 1.01}, {"mode": True}, {"extra": 1}, {"r": "-2"}):
      with self.subTest(section=section), self.assertRaises(gate.GateConfigError):
        gate.parse_brake(section)

  def test_good_values_and_defaults(self):
    self.assertEqual(gate.parse_tiers(None), CFG)
    self.assertEqual(gate.parse_tiers({"window_trades": 5, "min_trades": 5, "recover_trades": 5}).window_trades, 5)
    self.assertEqual(gate.parse_brake({"mode": "off"}).mode, "off")

  def test_a_bad_section_fails_configuration_loading(self):
    from app.core import config as core_config

    class Node:
      def __init__(self, **values):
        self.__dict__.update(values)

    with mock.patch.object(core_config, "_load_document", return_value={}), mock.patch.object(core_config, "_apply_secrets"), \
         mock.patch.object(core_config, "native_config", return_value=Node(live_risk_tiers={"min_trades": 2}, day_brake={})):
      with self.assertRaises(core_config.ConfigurationError):
        core_config.load_runtime_config("/nonexistent.yml")


class TierTests(unittest.TestCase):
  def test_thirty_trades_at_minus_five_hundredths_is_probation(self):
    tier = gate.evaluate(series(*[-0.05] * 30), CFG)
    self.assertEqual((tier.tier, tier.multiplier, tier.n), ("probation", 0.25, 30))
    self.assertAlmostEqual(tier.expectancy_r, -0.05)

  def test_plus_two_hundredths_is_full(self):
    tier = gate.evaluate(series(*[0.02] * 30), CFG)
    self.assertEqual((tier.tier, tier.multiplier), ("full", 1.0))

  def test_fourteen_losses_are_still_new_and_full_size_by_the_min_trades_rule_alone(self):
    tier = gate.evaluate(series(*[-1.0] * 14), LEGACY)
    self.assertEqual((tier.tier, tier.multiplier, tier.n), ("new", 1.0, 14))
    self.assertEqual(gate.evaluate(series(*[-1.0] * 15), LEGACY).tier, "probation")

  def test_confidence_puts_a_clearly_losing_strategy_on_probation_before_fifteen_trades(self):
    # the posterior of eight stops in a row: mean -1.0, sd floored at 0.1R, so P(true mean < 0) is 1
    losing = gate.evaluate(series(*[-1.0] * 8), CFG)
    self.assertEqual((losing.tier, losing.multiplier, losing.n), ("probation", 0.25, 8))
    self.assertGreaterEqual(losing.p_below, 0.99)
    self.assertEqual(gate.evaluate(series(*[-1.0] * 7), CFG).tier, "new")  # below confidence_min_trades nothing is judged
    # a noisy record with a slightly negative mean is not evidence: the min_trades rule alone would decide at 15, the posterior does not
    noisy = gate.evaluate(series(*[-1.0, 0.9] * 7), CFG)
    self.assertEqual(noisy.tier, "new")
    self.assertLess(noisy.p_below, 0.9)
    self.assertEqual(gate.evaluate(series(*[-1.0, 0.9] * 7 + [-1.0]), CFG).tier, "probation")  # and at 15 the old rule still applies

  def test_the_posterior_matches_the_formula(self):
    window = [-1.0, 0.5, -1.0, 0.35, -0.2, 0.4, -1.0, 0.3]
    n, m = len(window), sum(window) / len(window)
    s = (sum((x - m) ** 2 for x in window) / (n - 1)) ** 0.5
    precision = 1 / 0.5**2 + n / s**2
    mean = (n * m / s**2) / precision
    z = (0 - mean) * precision**0.5
    expected = 0.5 * (1 + math.erf(z / 2**0.5))
    self.assertAlmostEqual(gate.p_mean_below(window, 0.0, 0.5), expected, places=12)
    self.assertIsNone(gate.p_mean_below([1.0], 0.0, 0.5))
    self.assertAlmostEqual(gate.p_mean_below([0.35] * 9, 0.0, 0.5), 0.0, places=6)  # identical wins: the sd floor keeps it finite, and the answer is "not below zero"

  def test_confidence_can_be_switched_off_and_is_validated(self):
    self.assertEqual(gate.evaluate(series(*[-1.0] * 8), LEGACY).tier, "new")
    for bad in ({"confidence": 0.5}, {"confidence": 1.5}, {"confidence_min_trades": 4}, {"confidence_min_trades": 31}, {"prior_sd_r": 0}):
      with self.assertRaises(gate.GateConfigError, msg=bad):
        gate.parse_tiers(bad)
    self.assertEqual(gate.parse_tiers({"confidence": 1.0}).confidence, 1.0)

  def test_only_the_last_window_counts(self):
    self.assertEqual(gate.evaluate(series(*([-1.0] * 40 + [0.5] * 30)), CFG).tier, "full")  # probation while losing, recovered by ten good trades
    self.assertEqual(gate.evaluate(series(*([-1.0] * 40 + [0.05] * 9)), CFG).tier, "probation")
    self.assertEqual(gate.evaluate(series(*([0.5] * 40 + [-0.05] * 5)), CFG).tier, "full")  # 5 bad trades do not move a 30 trade mean

  def test_recovery_needs_ten_trades_after_probation_began(self):
    base = [-1.0] * 30  # the last ten trades are judged: nine good ones and one old loss do not average to zero
    for good, expected in ((9, "probation"), (10, "full")):
      with self.subTest(good=good):
        self.assertEqual(gate.evaluate(series(*(base + [0.1] * good)), CFG).tier, expected)
    # ten trades whose mean is negative do not recover it
    self.assertEqual(gate.evaluate(series(*(base + [0.3] * 5 + [-0.5] * 5)), CFG).tier, "probation")

  def test_a_recovered_strategy_does_not_flap_back_on_the_old_losses(self):
    history = [-1.0] * 30 + [0.1] * 10
    tier = gate.evaluate(series(*history), CFG)
    self.assertEqual(tier.tier, "full")
    self.assertEqual(tier.n, 10)  # the window restarted at the first recovery trade
    self.assertEqual(gate.evaluate(series(*(history + [-0.2])), CFG).tier, "full")

  def test_the_tier_is_a_pure_function_of_the_history(self):
    history = series(*([-0.1] * 20 + [0.2] * 4 + [-0.3] * 12))
    self.assertEqual(gate.evaluate(history, CFG), gate.evaluate(list(history), CFG))

  def test_unattributed_and_snapshotless_rows_are_not_judged(self):
    rows = rows_for("fvg", "XAU", [-1.0] * 20)
    rows += [{"group_id": "unattributed:9", "symbol": "XAU", "closed_at": 5000, "net_r": -9.0, "strategy_id": "fvg"},
             {"group_id": "v8:nosnapshot", "symbol": "XAU", "closed_at": 5001, "net_r": -9.0, "strategy_id": ""}]
    grouped = gate.group_rows(rows)
    self.assertEqual(list(grouped), [("XAU", "fvg")])
    self.assertEqual(len(grouped[("XAU", "fvg")]), 20)


class OwnerListTests(unittest.TestCase):
  LISTED = gate.TierSettings(probation_strategies=("demand",))

  def test_the_shipped_configuration_lists_demand_flip_zone_and_order_block(self):
    self.assertEqual(gate.tier_settings().probation_strategies, ("demand", "flip_zone", "order_block"))

  def test_a_listed_strategy_is_on_probation_before_its_first_trade(self):
    tier = gate.evaluate([], self.LISTED, forced=True)
    self.assertEqual((tier.tier, tier.multiplier, tier.n), ("probation", 0.25, 0))
    self.assertEqual(gate.evaluate([], self.LISTED, forced=False).tier, "new")

  def test_it_leaves_probation_after_ten_settled_trades_with_a_non_negative_mean(self):
    good = [0.2] * 10
    self.assertEqual(gate.evaluate(series(*good[:9]), self.LISTED, forced=True).tier, "probation")
    self.assertEqual(gate.evaluate(series(*good), self.LISTED, forced=True).tier, "full")
    self.assertEqual(gate.evaluate(series(*([-0.5] * 5 + [0.3] * 5)), self.LISTED, forced=True).tier, "probation", "the last ten average below zero")
    self.assertEqual(gate.evaluate(series(*([-1.0] * 12)), self.LISTED, forced=True).tier, "probation")

  def test_bad_lists_fail_closed(self):
    for listed in ("demand", ["demand", "demand"], [""], [1], ["not_a_strategy"], [["demand"]]):
      with self.subTest(listed=listed), self.assertRaises(gate.GateConfigError):
        gate.parse_tiers({"probation_strategies": listed})
    self.assertEqual(gate.parse_tiers({"probation_strategies": ["demand", "flip_zone"]}).probation_strategies, ("demand", "flip_zone"))


class SizeTests(unittest.TestCase):
  def test_a_percent_below_the_minimum_lot_is_raised_to_exactly_the_minimum(self):
    percent, floored = gate.floor_percent_to_min_lot(Decimal("0.1"), equity=200.0, stop_pips=60.0, pip_value_per_lot=1.0)
    self.assertTrue(floored)
    lots = 200.0 * float(percent) / 100 / 60.0
    self.assertGreaterEqual(lots, 0.01)
    self.assertLess(lots, 0.0101)
    self.assertEqual(gate.floor_percent_to_min_lot(Decimal("0.5"), equity=200.0, stop_pips=60.0, pip_value_per_lot=1.0), (Decimal("0.5"), False))
    self.assertEqual(gate.floor_percent_to_min_lot(Decimal("0.1"), equity=None, stop_pips=60.0, pip_value_per_lot=1.0), (Decimal("0.1"), False))

  def test_the_equity_table_multiplier_is_raised_only_as_far_as_the_minimum_lot_needs(self):
    scaled, floored = gate.scale_multiplier(Decimal("1"), Decimal("0.125"), symbol="XAU", equity=250.0)  # table 0.02 lots
    self.assertTrue(floored)
    self.assertEqual(planned_lots(symbol="XAU", equity=250.0, sizing_mode="equity_table", risk_multiplier=float(scaled), risk_percent=0, stop_pips=0, pip_value_per_lot=0), 0.01)
    self.assertEqual(gate.scale_multiplier(Decimal("1"), Decimal("0.25"), symbol="XAU", equity=1100.0), (Decimal("0.25"), False))
    self.assertEqual(gate.scale_multiplier(Decimal("1.5"), Decimal("1"), symbol="XAU", equity=1100.0), (Decimal("1.5"), False))

  def test_the_risk_leg_scales_and_never_goes_below_the_minimum(self):
    self.assertEqual(gate.scale_leg_lots(Decimal("0.05"), Decimal("0.25")), Decimal("0.01"))
    self.assertEqual(gate.scale_leg_lots(Decimal("0.05"), Decimal("1")), Decimal("0.05"))
    self.assertEqual(gate.scale_leg_lots(Decimal("0.02"), Decimal("0.25")), Decimal("0.01"))
    self.assertEqual(gate.scale_leg_lots(Decimal("0.20"), Decimal("0.5")), Decimal("0.10"))

  def test_a_risk_sized_pack_scales_total_and_remainder_together(self):
    from types import SimpleNamespace

    from app.autotrade.trade_plan import TradePlanRiskLeg
    from app.autotrade.trade_plan_builder import pack_risk_sizing

    cfg = SimpleNamespace(sizing=SimpleNamespace(mode="risk", apply=True, risk_percent=2.0), units=SimpleNamespace(pip_value_per_lot=10.0))
    leg = TradePlanRiskLeg(price=Decimal("1.0950"), lots=Decimal("0.01"))
    full = pack_risk_sizing(cfg, account_equity=1000.0, risk_leg=None, stop_price=Decimal("1.0900"), pip_size=Decimal("0.0001"))
    quarter = pack_risk_sizing(cfg, account_equity=1000.0, risk_leg=None, stop_price=Decimal("1.0900"), pip_size=Decimal("0.0001"), risk_scale=Decimal("0.25"))
    self.assertEqual((full, quarter), ((Decimal("2.0"), Decimal("2.0")), (Decimal("0.500"), Decimal("0.500"))))
    with_leg = pack_risk_sizing(cfg, account_equity=1000.0, risk_leg=leg, stop_price=Decimal("1.0900"), pip_size=Decimal("0.0001"), risk_scale=Decimal("0.25"))
    self.assertEqual(with_leg[1], Decimal("0.500"))
    self.assertLess(with_leg[0], with_leg[1])


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class StateTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    self.client = fake_aioredis.FakeRedis(decode_responses=True)
    self.sent: list[str] = []

    async def send(text):
      self.sent.append(text)

    self.send = send

  def loader(self, rows):
    async def load():
      return rows

    return load

  async def test_recompute_stores_the_state_reports_changes_and_counts_the_gauge(self):
    rows = rows_for("range_scalp", "XAU", [-0.05] * 30)
    changes = await gate.recompute(self.client, loader=self.loader(rows), now=NOW)
    self.assertEqual([(c["strategy"], c["old"], c["new"]) for c in changes], [("range_scalp", "new", "probation")])
    state = json.loads(await self.client.get("auto_trade:gate:XAU:range_scalp"))
    self.assertEqual((state["tier"], state["multiplier"], state["n"]), ("probation", 0.25, 30))
    self.assertEqual(await self.client.hget("auto_trade:metrics:XAU:strategy_tier", "strategy=range_scalp"), "1")
    self.assertEqual(await gate.recompute(self.client, loader=self.loader(rows), now=NOW + 5), [], "no change, no card")
    card = gate.change_card(changes[0])
    for needle in ("XAU range_scalp", "new → <b>probation</b>", "n 30", "−0.05R".replace("−", "-"), "×0.25"):
      self.assertIn(needle, card)

  async def test_a_new_strategy_version_starts_again_at_new(self):
    rows = rows_for("range_scalp", "XAU", [-0.05] * 30, start=1000)
    with mock.patch.object(gate, "configured_version", lambda strategy: "v1"):
      await gate.recompute(self.client, loader=self.loader(rows), now=NOW)
      self.assertEqual(json.loads(await self.client.get("auto_trade:gate:XAU:range_scalp"))["tier"], "probation")
    with mock.patch.object(gate, "configured_version", lambda strategy: "v2"):
      changes = await gate.recompute(self.client, loader=self.loader(rows), now=NOW + 3600)
    state = json.loads(await self.client.get("auto_trade:gate:XAU:range_scalp"))
    self.assertEqual((state["tier"], state["n"], state["version"]), ("new", 0, "v2"))
    self.assertEqual([(c["old"], c["new"]) for c in changes], [("probation", "new")])
    # rows closed after the new version went live are its own
    later = rows + rows_for("range_scalp", "XAU", [-1.0] * 15, start=NOW + 7200)
    with mock.patch.object(gate, "configured_version", lambda strategy: "v2"):
      await gate.recompute(self.client, loader=self.loader(later), now=NOW + 9000)
    self.assertEqual(json.loads(await self.client.get("auto_trade:gate:XAU:range_scalp"))["tier"], "probation")

  async def test_decide_reads_the_state_and_never_raises(self):
    await gate.recompute(self.client, loader=self.loader(rows_for("fvg", "XAU", [-0.05] * 30)), now=NOW)

    async def calm(start):
      return {"r": -0.5, "n": 2, "usd": -10.0}

    with mock.patch.object(gate, "day_realized", lambda **kw: calm(0)):
      probation = await gate.decide(self.client, "XAU", "fvg", now=NOW, send=self.send)
      unknown = await gate.decide(self.client, "XAU", "never_seen", now=NOW, send=self.send)
    self.assertEqual((probation.tier, probation.multiplier, probation.brake), ("probation", Decimal("0.25"), False))
    self.assertEqual((unknown.tier, unknown.multiplier), ("new", Decimal("1")))
    self.assertEqual(probation.label(), "probation ×0.25")
    self.assertIsNone(unknown.label())

  async def test_the_brake_latches_at_minus_two_r_and_the_roll_releases_it(self):
    today = {"r": -1.9, "n": 4, "usd": -40.0}

    async def day(start):
      return dict(today)

    roll = last_roll(NOW)
    first = await gate.brake_state(self.client, now=NOW, loader=day)
    self.assertFalse(first["engaged"])
    today.update(r=-2.0, n=5, usd=-60.0)
    second = await gate.brake_state(self.client, now=NOW + 60, loader=day)
    self.assertTrue(second["engaged"] and second["newly"])
    today.update(r=-0.4)  # a settlement lifts the day above -2R: the brake is NOT released before the roll
    third = await gate.brake_state(self.client, now=NOW + 3600, loader=day)
    self.assertTrue(third["engaged"] and not third["newly"])
    self.assertEqual(third["r"], -2.0)
    after_roll = await gate.brake_state(self.client, now=roll + DAY + 120, loader=day)
    self.assertFalse(after_roll["engaged"])
    self.assertIn("Day risk brake", gate.brake_card(second, gate.brake_settings()))

  async def test_decide_stacks_the_brake_on_the_tier_and_counts_it_once(self):
    await gate.recompute(self.client, loader=self.loader(rows_for("fvg", "XAU", [-0.05] * 30)), now=NOW)

    async def day(**kw):
      return {"roll": last_roll(NOW), "r": -2.4, "trades": 6, "usd": -90.0}

    with mock.patch.object(gate, "day_realized", day):
      one = await gate.decide(self.client, "XAU", "fvg", now=NOW, send=self.send)
      two = await gate.decide(self.client, "XAU", "never_seen", now=NOW + 5, send=self.send)
    self.assertEqual((one.multiplier, one.brake), (Decimal("0.125"), True))
    self.assertEqual(two.multiplier, Decimal("0.5"))
    self.assertEqual(len(self.sent), 1, "one card when the brake engages")
    self.assertEqual(await self.client.hget("auto_trade:metrics:XAU", "day_brake_engaged"), "1")
    self.assertEqual(one.label(), "probation + day brake ×0.125")
    self.assertIn("day_brake:engaged", one.tags())

  async def test_a_listed_strategy_trades_at_probation_size_with_no_history_and_other_symbols_too(self):
    listed = gate.TierSettings(probation_strategies=("demand",))

    async def calm(**kwargs):
      return {"roll": 0, "r": 0.0, "trades": 0, "usd": 0.0}

    with mock.patch.object(gate, "tier_settings", lambda: listed), mock.patch.object(gate, "day_realized", calm):
      demand = await gate.decide(self.client, "XAU", "demand", now=NOW, send=self.send)
      other = await gate.decide(self.client, "XAU", "fvg", now=NOW, send=self.send)
      await gate.recompute(self.client, loader=self.loader(rows_for("demand", "EURUSD", [0.1] * 10)), now=NOW)
      recovered = await gate.decide(self.client, "EURUSD", "demand", now=NOW, send=self.send)
      lines = "\n".join(await gate.recon_lines(self.client, now=NOW, loader=lambda start: calm()))
    self.assertEqual((demand.tier, demand.multiplier), ("probation", Decimal("0.25")))
    self.assertEqual((other.tier, other.multiplier), ("new", Decimal("1")))
    self.assertEqual((recovered.tier, recovered.multiplier), ("full", Decimal("1")))
    self.assertIn("Owner probation list", lines)

  async def test_mode_off_is_full_size(self):
    off = gate.TierSettings(mode="off")
    with mock.patch.object(gate, "tier_settings", lambda: off), mock.patch.object(gate, "brake_settings", lambda: gate.BrakeSettings(mode="off")):
      decision = await gate.decide(self.client, "XAU", "fvg", now=NOW, send=self.send)
    self.assertEqual((decision.multiplier, decision.tier, decision.brake), (Decimal("1"), "off", False))
    self.assertEqual(await gate.recompute(self.client, loader=self.loader([]), now=NOW), [])

  async def test_the_recon_card_lines_hold_the_table_and_the_day(self):
    await gate.recompute(self.client, loader=self.loader(rows_for("fvg", "XAU", [-0.05] * 30) + rows_for("crt", "XAU", [0.2] * 20)), now=NOW)

    async def day(start):
      return {"r": -2.1, "n": 7, "usd": -80.0}

    await gate.brake_state(self.client, now=NOW, loader=day)
    lines = "\n".join(await gate.recon_lines(self.client, now=NOW, loader=day))
    self.assertIn("XAU fvg: probation ×0.25", lines)
    self.assertIn("XAU crt: full ×1", lines)
    self.assertIn("brake engaged", lines)
    self.assertLess(lines.index("fvg"), lines.index("crt"), "probation rows come first")


def inside_quote(trade):
  zone = trade["envelope"]["payload"]["entry"]
  middle = round((zone["low"] + zone["high"]) / 2, 2)
  return middle - 0.06, middle + 0.06


def stripped(plan):
  """A published plan without the size-dependent fields: everything the owner's technique decided."""
  plan = copy.deepcopy(plan)
  plan["risk"].pop("risk_percent", None)
  plan["risk"].pop("risk_multiplier", None)
  plan["risk"].pop("max_group_risk_percent", None)  # the group ceiling follows the full size (max(2.0, pack percent)); probation sits under it
  plan["entry"].get("risk_leg") and plan["entry"]["risk_leg"].pop("lots", None)
  plan["analysis"]["tags"] = [tag for tag in plan["analysis"]["tags"] if not tag.startswith(("risk_tier:", "risk_multiplier:", "day_brake:"))]
  return plan


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis and lupa are not installed")
class PlanTests(unittest.IsolatedAsyncioTestCase):
  def setUp(self):
    self.snapshots = []
    self.sent = []

    async def no_news(symbol, now):
      return None

    async def keep_snapshot(snapshot):
      self.snapshots.append(snapshot)
      return True

    async def send(text):
      self.sent.append(text)

    self.day = {"roll": 0, "r": 0.0, "trades": 0, "usd": 0.0}

    async def day_realized(**kw):
      return dict(self.day)

    for patch in (mock.patch.object(worker, "_news_guard_hit", no_news), mock.patch.object(worker, "record_plan_snapshot", keep_snapshot),
                  mock.patch.object(gate, "_send_owner", send), mock.patch.object(gate, "day_realized", day_realized)):
      patch.start()
      self.addCleanup(patch.stop)

  async def publish(self, tier_rows=None, *, equity=1100.0, day_r=0.0, trade=BUY, clock_offset=330):
    client = fake_aioredis.FakeRedis(decode_responses=True)
    raw = copy.deepcopy(trade["envelope"])
    created = raw["payload"]["created_at"]
    match = go.build_strategy_match(parse(raw), profile=go.REVIEWED_SCOPES[raw["payload"]["strategy"]], now=created + 330)
    clock = created + clock_offset
    self.day.update(r=day_r)
    if tier_rows is not None:
      await gate.recompute(client, loader=lambda: _async(tier_rows), now=clock)

    class PinnedDatetime:
      @staticmethod
      def now(tz=None):
        return datetime.datetime.fromtimestamp(clock, tz)

    await GoOpportunityPolicy._store_match(client, match, created + 330)
    await GoOpportunityPolicy._advance_setup(client, match)
    await client.set("analysis:zone_book:XAU", json.dumps({"symbol": "XAU", "generated_at": clock, "barriers": []}))
    for pair in ("XAU", "EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      await client.set(f"auto_trade:executor_snapshot:{pair}", json.dumps({"account_equity": equity, "updated_at": time.time(), "group_ids": [], "ready": True}))
    bid, ask = inside_quote(trade)
    with mock.patch.object(worker, "datetime", PinnedDatetime):
      plan_id = await _publish_trade_plan_v8(client, "XAU", AutoTradeSpot(price=(bid + ask) / 2, ts=clock, fresh=True, bid=bid, ask=ask), match, regime=None, frames=None)
    plans = [json.loads(fields["payload"]) for _id, fields in await client.xrange("execution:trade_plans")]
    return plan_id, plans, client

  def lots(self, plan, equity=1100.0):
    """Main-ladder lots as the executor sizes a risk-sized XAU plan: budget / (worst leg to stop in pips x $10 a pip per lot), floored to 0.01."""
    stop = float(plan["stop"]["price"])
    prices = [float(leg["price"]) for leg in plan["entry"]["legs"]] or [float(plan["entry"]["order_price"])]
    worst = max(prices) if plan["analysis"]["direction"] == "BUY" else min(prices)
    budget = equity * float(plan["risk"]["risk_percent"]) / 100.0
    return math.floor(budget / (abs(worst - stop) / 0.1 * 10.0) * 100.0 + 1e-9) / 100.0

  def loss_at_stop(self, plan, equity):
    """Total loss at the stop: the ladder's lots on every leg plus the separately-sized risk leg."""
    stop = float(plan["stop"]["price"])
    main = self.lots(plan, equity)
    ladder = sum(main * float(leg["volume_ratio"]) * abs(float(leg["price"]) - stop) / 0.1 * 10.0 for leg in plan["entry"]["legs"])
    leg = plan["entry"].get("risk_leg")
    return ladder + (float(leg["lots"]) * abs(float(leg["price"]) - stop) / 0.1 * 10.0 if leg else 0.0)

  async def test_a_probation_plan_is_a_quarter_of_the_risk_and_otherwise_identical(self):
    equity = 8000.0  # large enough that no step or minimum lot hides the ratio
    _, full, _ = await self.publish(rows_for("fvg", "XAU", [0.05] * 30), equity=equity)
    _, probation, client = await self.publish(rows_for("fvg", "XAU", [-0.05] * 30), equity=equity)
    self.assertEqual((len(full), len(probation)), (1, 1))
    self.assertEqual(full[0]["sizing"]["mode"], "risk")
    self.assertLessEqual(self.loss_at_stop(full[0], equity), equity * 0.04 + 1e-6)
    ratio = self.loss_at_stop(probation[0], equity) / self.loss_at_stop(full[0], equity)
    self.assertAlmostEqual(ratio, 0.25, delta=0.03)
    # byte-identical decisions: stop, entry (legs, zone, expiry), targets, management, source structure
    self.assertEqual(stripped(full[0]), stripped(probation[0]))
    for key in ("stop", "targets", "management"):
      self.assertEqual(json.dumps(full[0][key], sort_keys=True), json.dumps(probation[0][key], sort_keys=True))
    self.assertEqual(json.dumps(full[0]["entry"]["legs"], sort_keys=True), json.dumps(probation[0]["entry"]["legs"], sort_keys=True))
    # the risk leg scales with the plan, within the minimum lot
    self.assertLess(Decimal(probation[0]["entry"]["risk_leg"]["lots"]), Decimal(full[0]["entry"]["risk_leg"]["lots"]))
    self.assertGreaterEqual(Decimal(probation[0]["entry"]["risk_leg"]["lots"]), Decimal("0.01"))
    self.assertIn("risk_tier:probation", probation[0]["analysis"]["tags"])
    self.assertIn("risk_multiplier:0.25", probation[0]["analysis"]["tags"])
    admission = self.snapshots[-1]["admission"]
    self.assertEqual((admission["risk_tier"], admission["risk_multiplier"], admission["day_brake"]), ("probation", 0.25, False))
    self.assertEqual(await client.hget("auto_trade:metrics:XAU:plan_risk_tier", "strategy=fvg:symbol=XAU:tier=probation"), "1")

  async def test_a_plan_of_a_listed_strategy_is_sized_down_before_any_trade(self):
    equity = 8000.0
    _, full, _ = await self.publish(None, equity=equity)
    with mock.patch.object(gate, "tier_settings", lambda: gate.TierSettings(probation_strategies=("fvg",))):
      _, listed, _ = await self.publish(None, equity=equity)
    self.assertAlmostEqual(self.loss_at_stop(listed[0], equity) / self.loss_at_stop(full[0], equity), 0.25, delta=0.03)
    self.assertIn("risk_tier:probation", listed[0]["analysis"]["tags"])
    self.assertEqual(stripped(full[0]), stripped(listed[0]))

  async def test_a_small_account_cannot_go_below_the_minimum_lot_on_probation(self):
    _, full, _ = await self.publish(rows_for("fvg", "XAU", [0.05] * 30), equity=1100.0)
    _, probation, _ = await self.publish(rows_for("fvg", "XAU", [-0.05] * 30), equity=1100.0)
    self.assertLessEqual(self.loss_at_stop(full[0], 1100.0), 1100.0 * 0.04 + 1e-6)
    self.assertGreaterEqual(self.lots(probation[0], 1100.0), 0.01)
    self.assertLessEqual(self.lots(probation[0], 1100.0), self.lots(full[0], 1100.0))
    self.assertLess(Decimal(probation[0]["risk"]["risk_percent"]), Decimal(full[0]["risk"]["risk_percent"]) + Decimal("0.0001"))

  async def test_a_full_and_a_new_strategy_trade_at_full_size(self):
    _, full, _ = await self.publish(rows_for("fvg", "XAU", [0.02] * 30))
    _, new, _ = await self.publish(rows_for("fvg", "XAU", [-1.0, 0.9] * 7))
    _, nothing, _ = await self.publish(None)
    for plans in (full, new, nothing):
      self.assertEqual(Decimal(plans[0]["risk"]["risk_percent"]), Decimal(nothing[0]["risk"]["risk_percent"]))
      self.assertLessEqual(self.loss_at_stop(plans[0], 1100.0), 1100.0 * 0.04 + 1e-6)
    self.assertIn("risk_tier:full", full[0]["analysis"]["tags"])
    self.assertIn("risk_tier:new", new[0]["analysis"]["tags"])

  async def test_minus_two_r_halves_every_later_plan_of_the_day_and_stacks_on_probation(self):
    equity = 8000.0
    _, base, _ = await self.publish(None, day_r=0.0, equity=equity)
    _, plain, _ = await self.publish(None, day_r=-2.0, equity=equity)
    self.assertIn("day_brake:engaged", plain[0]["analysis"]["tags"])
    self.assertAlmostEqual(self.loss_at_stop(plain[0], equity) / self.loss_at_stop(base[0], equity), 0.5, delta=0.03)
    _, both, _ = await self.publish(rows_for("fvg", "XAU", [-0.05] * 30), day_r=-2.0, equity=equity)
    self.assertAlmostEqual(self.loss_at_stop(both[0], equity) / self.loss_at_stop(base[0], equity), 0.125, delta=0.03)
    self.assertIn("risk_multiplier:0.125", both[0]["analysis"]["tags"])
    _, calm, _ = await self.publish(None, day_r=-1.99, equity=equity)
    self.assertEqual(calm[0]["risk"]["risk_percent"], base[0]["risk"]["risk_percent"])
    self.assertEqual(len(self.sent), 2, "a card each time the brake engaged on a fresh day state")
    self.assertTrue(all("Day risk brake" in text for text in self.sent))

  async def test_the_size_never_goes_below_the_minimum_lot(self):
    _, plans, _ = await self.publish(rows_for("fvg", "XAU", [-0.05] * 30), equity=250.0, day_r=-2.0)
    self.assertEqual(len(plans), 1, "a plan is published, not refused")
    self.assertGreaterEqual(self.lots(plans[0], 250.0), 0.01)

  async def test_the_trade_card_shows_no_risk_line_but_the_plan_still_carries_the_tier(self):
    from app.autotrade import setup_card

    plan_id, plans, _ = await self.publish(rows_for("fvg", "XAU", [-0.05] * 30))
    match = go.build_strategy_match(parse(copy.deepcopy(BUY["envelope"])), profile=go.REVIEWED_SCOPES["fvg"], now=BUY["envelope"]["payload"]["created_at"] + 330)
    self.assertNotIn("Risk:", setup_card.format_plan_published_root_card(match))
    self.assertFalse(hasattr(setup_card, "published_plan_risk_note"))
    self.assertIn("risk_tier:probation", plans[0]["analysis"]["tags"])  # owner 17 Dec 2026: off the card, still on the plan and in /recon


async def _async(value):
  return value


class LotFloorTests(unittest.IsolatedAsyncioTestCase):
  """LOT1: the multipliers reduce the size, not below 0.04 lot and never above the full 4% size (XAU)."""

  setUp, publish, lots, loss_at_stop = PlanTests.setUp, PlanTests.publish, PlanTests.lots, PlanTests.loss_at_stop

  async def no_risk_leg(self, scale, *, equity):
    """A plan with no risk leg and a 60-pip stop, so the full size is the whole 4% budget."""
    with mock.patch.object(builder, "plan_risk_leg", lambda **kw: None):
      return await self.run_publish(scale, equity=equity)

  async def run_publish(self, scale, *, equity):
    tiers = None if scale == "full" else rows_for("fvg", "XAU", [-0.05] * 30)
    _, plans, _ = await self.publish(tiers, equity=equity, day_r=-2.0 if scale == "braked" else 0.0)
    return plans[0], self.snapshots[-1]["admission"]

  async def test_the_floor_and_the_full_size_bound_the_ladder(self):
    for equity, wanted in ((1100.0, {"full": 0.07, "probation": 0.04, "braked": 0.04}), (500.0, {"full": 0.03, "probation": 0.03, "braked": 0.03})):
      for scale, lots in wanted.items():
        with self.subTest(equity=equity, scale=scale):
          plan, admission = await self.no_risk_leg(scale, equity=equity)
          stop_pips = admission["fixed_stop_pips"]
          self.assertEqual(stop_pips, 60)
          self.assertEqual(self.lots(plan, equity), lots)
          self.assertEqual((admission["floored_lots"], admission["base_lots"]), (lots, wanted["full"]))
          self.assertEqual(admission["target_count"], len(plan["targets"]))
          self.assertEqual(len(plan["targets"]), 4)
          self.assertAlmostEqual(admission["effective_risk_percent"], 100.0 * lots * 600.0 / equity, places=3)
          self.assertLessEqual(self.loss_at_stop(plan, equity), equity * 0.04 + 1e-6)

  async def test_with_the_risk_leg_the_total_stays_inside_the_full_size(self):
    full, full_admission = await self.run_publish("full", equity=1100.0)
    braked, admission = await self.run_publish("braked", equity=1100.0)
    self.assertEqual((self.lots(full), self.lots(braked)), (0.06, 0.04))  # the 0.05 risk leg takes its share of the 4% first
    self.assertEqual(admission["base_lots"], full_admission["base_lots"])
    self.assertEqual(admission["size_multiplier"], 0.125)
    self.assertLess(self.loss_at_stop(braked, 1100.0), self.loss_at_stop(full, 1100.0))
    self.assertLessEqual(self.loss_at_stop(full, 1100.0), 44.0 + 1e-6)
    self.assertEqual(stripped(full), stripped(braked))

  async def test_the_floor_survives_a_slightly_lower_executor_equity(self):
    plan, _ = await self.run_publish("braked", equity=1100.0)
    self.assertEqual(self.lots(plan, 1100.0 * 0.95), 0.04)

  async def test_no_floor_key_is_the_old_behaviour(self):
    with mock.patch.object(builder, "min_lots_after_multipliers", lambda cfg: None):
      plan, admission = await self.run_publish("braked", equity=1100.0)
    self.assertEqual(self.lots(plan), 0.01)
    self.assertNotIn("floored_lots", admission)


class LotFloorConfigTests(unittest.TestCase):
  def test_only_xau_declares_the_floor(self):
    from app.autotrade.execution_policy import _instrument_context
    from app.core.config import runtime_config

    self.assertEqual(gate.min_lots_after_multipliers(_instrument_context("XAU", runtime_config)), Decimal("0.04"))
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      self.assertIsNone(gate.min_lots_after_multipliers(_instrument_context(symbol, runtime_config)))

  def test_bad_values_fail_closed(self):
    for value in (0, -0.04, 0.005, 0.015, "0.04", True):
      cfg = types.SimpleNamespace(execution=types.SimpleNamespace(auto_sizing={"min_lots_after_multipliers": value}))
      with self.subTest(value=value), self.assertRaises(gate.GateConfigError):
        gate.min_lots_after_multipliers(cfg)


class RiskSizedPlanTests(unittest.TestCase):
  """An FX plan is risk-sized (2% of equity at the stop): the executor sizes from ``risk_percent``, so that is what scales."""

  def plan(self, scale, *, equity):
    from app.autotrade import trade_plan_builder as builder
    from app.autotrade.execution_policy import _instrument_context
    from app.core.config import runtime_config
    from tests.test_tl_live2_single_price import ENVELOPES, match_for, with_execution

    raw = with_execution(ENVELOPES["m15"], 1.11970)
    return builder.build_trade_plan_from_strategy_match(
      match_for(raw), plan_id="plan", setup_id="setup", thesis_id="thesis", pip_size=Decimal("0.0001"), spot_price=1.1197, regime=None, executable_quote=1.1197,
      cfg=_instrument_context("EURUSD", runtime_config), max_volume=100_000_000, now_ts=raw["payload"]["created_at"] + 40, account_equity=equity,
      pip_value_per_lot=10.0, risk_scale=scale, risk_tags=("risk_tier:probation",) if scale != 1 else (),
    )

  def test_the_percent_scales_and_the_geometry_does_not(self):
    full, probation = self.plan(Decimal("1"), equity=1000.0), self.plan(Decimal("0.25"), equity=1000.0)
    self.assertEqual(full.sizing.mode, "risk")
    self.assertEqual((full.risk.risk_percent, probation.risk.risk_percent), (Decimal("2.0"), Decimal("0.500")))
    for part in ("stop", "targets", "entry", "management"):
      self.assertEqual(getattr(full, part).to_dict() if hasattr(getattr(full, part), "to_dict") else [t.to_dict() for t in getattr(full, part)],
                       getattr(probation, part).to_dict() if hasattr(getattr(probation, part), "to_dict") else [t.to_dict() for t in getattr(probation, part)])
    stop_pips = abs(float(full.entry.order_price) - float(full.stop.price)) / 0.0001
    lots = lambda plan: 1000.0 * float(plan.risk.risk_percent) / 100 / (stop_pips * 10.0)
    self.assertAlmostEqual(lots(probation) / lots(full), 0.25)

  def test_a_size_below_the_minimum_lot_is_published_at_the_minimum_with_its_effective_risk(self):
    tiny = self.plan(Decimal("0.125"), equity=200.0)
    stop_pips = abs(float(tiny.entry.order_price) - float(tiny.stop.price)) / 0.0001
    lots = 200.0 * float(tiny.risk.risk_percent) / 100 / (stop_pips * 10.0)
    self.assertGreaterEqual(lots, 0.01)
    self.assertLess(lots, 0.0102)
    self.assertGreater(tiny.risk.risk_percent, Decimal("2.0") * Decimal("0.125"))  # the effective risk is higher than the tier says, and it is on the plan


class SwingFollowsTheTiersTests(unittest.TestCase):
  def draft(self, scale, *, equity=10_000.0):
    from app.autotrade import swing_lane
    from app.autotrade.swing_config import SwingSettings
    from tests.swing_support import DIGITS, NOW as SWING_NOW, PIP, PIP_VALUE, RATIOS, swing_match

    return swing_lane.build_swing_plan(
      swing_match("BUY", stop_pips=250.0), bid=4007.8, ask=4008.0, account_equity=equity, pip_size=PIP, pip_value_per_lot=PIP_VALUE, price_digits=DIGITS,
      max_volume=100_000_000, max_spread_ticks=60, ratio_table=RATIOS, settings=SwingSettings(enabled=True), entry_expires_at=SWING_NOW + 3_000, now=SWING_NOW,
      risk_scale=scale, risk_tags=("risk_tier:probation",) if scale != 1 else (),
    )

  def test_probation_scales_the_swing_plan_and_changes_nothing_else(self):
    full, probation = self.draft(Decimal("1")), self.draft(Decimal("0.25"))
    self.assertEqual((full.plan.risk.risk_percent, probation.plan.risk.risk_percent), (Decimal("2.0"), Decimal("0.500")))
    self.assertEqual(full.plan.risk.max_group_risk_percent, probation.plan.risk.max_group_risk_percent)
    self.assertAlmostEqual(float(probation.lots) / float(full.lots), 0.25, delta=0.01)
    a, b = full.plan.to_dict(), probation.plan.to_dict()
    for plan in (a, b):
      plan["risk"].pop("risk_percent")
      plan["analysis"]["tags"] = [t for t in plan["analysis"]["tags"] if not t.startswith("risk_tier:")]
    self.assertEqual(a, b)

  def test_the_swing_lane_is_never_below_the_minimum_lot_but_is_still_refused_when_two_percent_cannot_buy_it(self):
    from app.autotrade import swing_lane

    tiny = self.draft(Decimal("0.125"), equity=3_000.0)
    self.assertGreaterEqual(tiny.lots, Decimal("0.01"))
    with self.assertRaises(swing_lane.SwingPlanRejected):
      self.draft(Decimal("0.25"), equity=100.0)


class ManualIsUntouchedTests(unittest.TestCase):
  def test_a_manual_algo_plan_ignores_every_tier_and_the_brake(self):
    from app.signals import manual_plan
    from app.signals.manual_intent import ManualTradeIntent

    intent = ManualTradeIntent(
      intent_id="manual:1:0", manual_signal_id=1, revision=0, direction="BUY", symbol="XAU", entry_low=3760.0, entry_high=3762.0, sl=3750.0, tps=(3780.0, 3790.0),
      created_at=NOW, expires_at=NOW + 3600, setup_type="Manual", confluence=2, execution_mode="algo",
    )
    before = manual_plan.build_manual_trade_plan(intent, now_ts=NOW, account_equity=1100.0).to_dict()
    with open(manual_plan.__file__, encoding="utf-8") as source:
      self.assertNotIn("live_gate", source.read())
    with mock.patch.object(gate, "tier_settings", lambda: gate.TierSettings(probation_multiplier=0.1)), \
         mock.patch.object(gate, "brake_settings", lambda: gate.BrakeSettings(multiplier=0.1)):
      after = manual_plan.build_manual_trade_plan(intent, now_ts=NOW, account_equity=1100.0).to_dict()
    self.assertEqual(before, after)
    self.assertNotIn("risk_tier", json.dumps(after))
    self.assertEqual(before["risk"]["max_group_risk_percent"], "5.0")  # manual XAU plans use risk_percent (5%); only the Algo Bot's own plans use auto_risk_percent (4%)


@unittest.skipUnless(DSN, "set ACC1_TEST_DSN to run the database cases")
class DatabaseTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    import asyncpg

    from app.persistence import store

    await store.close_pool()
    store._pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
    await store.init_db()
    self.store = store
    async with store._connect() as db:
      await db.execute("TRUNCATE auto_trade_results, auto_trade_plan_snapshots, analysis_opportunities")

  async def asyncTearDown(self):
    await self.store.close_pool()

  async def seed(self, group, *, source, net_r, closed_at, strategy="fvg", stream="algo_auto", net_usd=None, snapshot=True):
    async with self.store._connect() as db:
      await db.execute(
        "INSERT INTO auto_trade_results (group_id, trade_key, trade_stream, result_pips, closed_at, symbol, net_r, net_usd, exit_source) "
        "VALUES ($1, 'k', $2, 0, $3, 'XAU', $4, $5, $6)", group, stream, closed_at, net_r, net_usd, source,
      )
      if snapshot:
        await db.execute(
          "INSERT INTO analysis_opportunities (opportunity_id, symbol, strategy, state, updated_at) VALUES ($1, 'XAU', $2, 'expired', 1) ON CONFLICT DO NOTHING",
          f"opp_{group}", strategy,
        )
        await db.execute(
          "INSERT INTO auto_trade_plan_snapshots (plan_id, opportunity_id, symbol, admitted_at, snapshot_version, admission, plan) VALUES ($1, $2, 'XAU', 1, 1, '{}', '{}')",
          group, f"opp_{group}",
        )

  async def test_only_broker_deal_attributed_algo_auto_rows_are_judged(self):
    await self.seed("v8:settled1", source="broker_deal", net_r=-1.0, closed_at=100)
    await self.seed("v8:settled2", source="broker_deal", net_r=2.0, closed_at=200, strategy="crt")
    await self.seed("v8:est1", source="estimated_quote", net_r=-5.0, closed_at=300)
    await self.seed("v8:est2", source="estimated_stop", net_r=-5.0, closed_at=301)
    await self.seed("v8:est3", source="runtime_reconcile", net_r=-5.0, closed_at=302)
    await self.seed("v8:est4", source=None, net_r=-5.0, closed_at=303)
    await self.seed("unattributed:77", source="broker_deal", net_r=-9.0, closed_at=304, snapshot=False)
    await self.seed("v8:manual", source="broker_deal", net_r=-9.0, closed_at=305, stream="algo_manual")
    await self.seed("v8:nosnapshot", source="broker_deal", net_r=-9.0, closed_at=306, snapshot=False)
    rows = await gate._load_settled()
    self.assertEqual({(r["group_id"], r["strategy_id"]) for r in rows}, {("v8:settled1", "fvg"), ("v8:settled2", "crt"), ("v8:nosnapshot", "")})
    grouped = gate.group_rows(rows)
    self.assertEqual(sorted(grouped), [("XAU", "crt"), ("XAU", "fvg")])

  async def test_the_day_counts_estimated_closes_until_they_settle(self):
    roll = last_roll(NOW)
    await self.seed("v8:a", source="estimated_quote", net_r=-1.2, closed_at=roll + 60, net_usd=None)
    await self.seed("v8:b", source="broker_deal", net_r=-0.9, closed_at=roll + 120, net_usd=-18.0)
    await self.seed("v8:old", source="broker_deal", net_r=-9.0, closed_at=roll - 60, net_usd=-90.0)
    await self.seed("unattributed:5", source="broker_deal", net_r=-9.0, closed_at=roll + 60, snapshot=False)
    await self.seed("v8:man", source="broker_deal", net_r=-9.0, closed_at=roll + 60, stream="algo_manual")
    day = await gate.day_realized(now=NOW)
    self.assertEqual((day["r"], day["trades"], day["usd"]), (-2.1, 2, -18.0))


def setUpModule() -> None:
  q2b_support.install()  # PR-Q2b: these fixtures include SL60 case a, which the shipped XAU configuration refuses


if __name__ == "__main__":
  unittest.main()
