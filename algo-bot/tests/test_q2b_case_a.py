"""PR-Q2b (22 Dec 2026): XAU refuses SL60 case a (``execution.entry_risk.case_a: refuse``); everything else is what it was.

Run from ``algo-bot``:  ``python -m unittest tests.test_q2b_case_a``.

These tests run on the SHIPPED configuration (no ``q2b_support.install()``): case a is refused, case b is planned as before, the ``case_a: trade`` default is the geometry of
PR-SL60 byte for byte, and no other symbol, lane or book is touched. Then the bookkeeping: the plan snapshot and counter carry the variant, and ``/recon`` reports the live
mean R by case against the replay row.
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

from app.autotrade import geometry_guard as guard  # noqa: E402
from app.autotrade import live_gate  # noqa: E402
from app.autotrade import plan_snapshot  # noqa: E402
from app.autotrade import risk_capped_entry as rc  # noqa: E402
from app.autotrade import trade_plan_builder as builder  # noqa: E402
from app.autotrade.execution_policy import _instrument_context, evaluate_execution_policy  # noqa: E402
from app.core.config import ConfigurationError, runtime_config  # noqa: E402
from tests import test_scalp_stop_cap as scalp  # noqa: E402
from tests.test_rc1_risk_capped_entry import PlanningTests as _Planning  # noqa: E402
from tests.test_trendline_timeframes import PIP  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: E402

  HAVE_FAKEREDIS = True
except Exception:  # pragma: no cover - the Redis-backed case needs fakeredis
  HAVE_FAKEREDIS = False

from tests import q2b_support  # noqa: E402


def setUpModule():
  # PR-SL60b: the pack's case-b limits are tested in tests.test_sl60b_case_b_limits; these fixtures put the case-b ladder far from the quote on purpose.
  q2b_support.lift_case_b_limits()


D = Decimal
PIPX = PIP["XAU"]
NOW = 1_800_000_000.0
DAY = 86400


class _Fixture(unittest.TestCase):
  """A 30-pip zone whose SHALLOW edge is ``shallow_pips`` from the structural stop S (the same fixture as tests.test_sl60_fixed_stop)."""

  @classmethod
  def setUpClass(cls):
    cls.cfg = _instrument_context("XAU", runtime_config)
    cls.helper = _Planning("test_a_wide_buy_zone_is_recalculated_and_planned_as_the_ladder")
    _Planning.setUpClass()
    cls.helper.cfg = _Planning.cfg

  def zone(self, direction, shallow_pips):
    sign = 1 if direction == "BUY" else -1
    stop = D("3880.00") if direction == "BUY" else D("3950.00")
    shallow = stop + sign * D(shallow_pips) / 10
    far = stop + sign * D(shallow_pips - 30) / 10
    low, high = (far, shallow) if direction == "BUY" else (shallow, far)
    return self.helper.match(direction, low=float(low), high=float(high), stop=float(stop)), stop

  def quote(self, direction, stop):
    return float(stop) + (18.0 if direction == "BUY" else -18.0)

  def with_case_a(self, value):
    parse = rc.parse_entry_risk
    return mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(parse(section), case_a=value))


class ConfigurationTests(unittest.TestCase):
  def test_the_shipped_xau_pack_refuses_case_a_and_no_other_symbol_does(self):
    xau = rc.entry_risk_settings(_instrument_context("XAU", runtime_config))
    self.assertEqual((xau.mode, xau.case_a, xau.geometry_variant), ("enforce", "refuse", "g2"))
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "GBPJPY"):
      other = rc.entry_risk_settings(_instrument_context(symbol, runtime_config))
      self.assertEqual((other.mode, other.case_a, other.geometry_variant), ("off", "trade", "v0"), symbol)

  def test_the_default_is_to_trade_case_a_and_a_bad_value_fails_at_load(self):
    self.assertEqual(rc.parse_entry_risk({"mode": "enforce"}).case_a, "trade")
    self.assertEqual(rc.parse_entry_risk({"mode": "enforce", "case_a": "refuse"}).case_a, "refuse")
    for bad in ("skip", True, 1):
      with self.subTest(bad=bad), self.assertRaises(rc.EntryRiskConfigError) as raised:
        rc.parse_entry_risk({"mode": "enforce", "case_a": bad})
      self.assertIn("execution.entry_risk.case_a", str(raised.exception))

  def test_case_a_refused_is_a_planning_refusal_the_gate_counts(self):
    self.assertIn(rc.CASE_A_REFUSED, rc.RISK_REJECTION_CODES)
    self.assertEqual(rc.CASE_A_REFUSED, "case_a_refused")


class RefusalTests(_Fixture):
  def test_case_a_is_refused_buy_and_sell_by_the_policy_and_the_builder(self):
    for direction in ("BUY", "SELL"):
      for shallow in (35, 45, 60):
        with self.subTest(direction=direction, shallow=shallow):
          match, stop = self.zone(direction, shallow)
          quote = self.quote(direction, stop)
          policy = self.helper.policy(match, quote)
          self.assertEqual((policy.allowed, policy.reason_code), (False, rc.CASE_A_REFUSED))
          self.assertEqual(policy.measured["sl60_case"], "a")
          with self.assertRaises(builder.TradePlanBuildRejected) as refused:
            self.helper.build(match, quote)
          self.assertEqual(refused.exception.reason_code, rc.CASE_A_REFUSED)
          self.assertIn("execution.entry_risk.case_a", str(refused.exception))

  def test_case_b_is_planned_exactly_as_with_case_a_traded(self):
    for direction in ("BUY", "SELL"):
      for shallow in (61, 75, 90):
        with self.subTest(direction=direction, shallow=shallow):
          match, stop = self.zone(direction, shallow)
          quote = self.quote(direction, stop)
          shipped = self.helper.build(match, quote).to_dict()
          with self.with_case_a("trade"):
            traded = self.helper.build(copy.deepcopy(match), quote).to_dict()
          self.assertEqual(json.dumps(shipped, sort_keys=True, default=str), json.dumps(traded, sort_keys=True, default=str))
          policy = self.helper.policy(match, quote)
          self.assertEqual((policy.allowed, policy.measured["sl60_case"], policy.measured["geometry_variant"]), (True, "b", "g2"))

  def test_with_the_key_removed_case_a_is_planned_as_in_pr_sl60(self):
    """Rollback: ``case_a: trade`` (the key deleted) gives back the stop pushed out to exactly 60 pips from the shallow entry, the 60/50/40 ladder and the risk leg."""
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction), self.with_case_a("trade"):
        match, stop = self.zone(direction, 45)
        quote = self.quote(direction, stop)
        policy = self.helper.policy(match, quote)
        self.assertEqual((policy.allowed, policy.measured["sl60_case"], policy.measured["geometry_variant"]), (True, "a", "v0"))
        plan = self.helper.build(match, quote)
        sign = 1 if direction == "BUY" else -1
        self.assertEqual((plan.entry.legs[0].price - plan.stop.price) * sign / PIPX, D("60.0"))
        self.assertEqual((stop - plan.stop.price) * sign, D("1.5"), "the stop moved out by 15 pips, never in")
        self.assertEqual(len(plan.entry.legs), 3)
        self.assertEqual((plan.entry.risk_leg.price - plan.stop.price) * sign / PIPX, D("15"))


class CountersAndSnapshotTests(_Fixture):
  def emitted(self, match, quote):
    seen = []
    policy = evaluate_execution_policy(
      match, spot_price=quote, regime="trend", pip_size=0.1, cfg=self.cfg, executable_quote=quote, metric_sink=lambda name, symbol, dims: seen.append((name, symbol, dims)),
    )
    return policy, seen

  def test_a_published_case_b_and_a_refused_case_a_are_counted_with_their_variant(self):
    for shallow, case in ((90, "b"), (45, "a")):
      with self.subTest(case=case):
        match, stop = self.zone("BUY", shallow)
        policy, seen = self.emitted(match, self.quote("BUY", stop))
        self.assertIn(("xau_geometry", "XAU", {"case": case, "variant": "g2"}), seen)
        self.assertEqual(policy.allowed, case == "b")

  def test_the_counter_says_v0_when_the_key_is_removed(self):
    match, stop = self.zone("BUY", 45)
    with self.with_case_a("trade"):
      _, seen = self.emitted(match, self.quote("BUY", stop))
    self.assertIn(("xau_geometry", "XAU", {"case": "a", "variant": "v0"}), seen)

  def test_the_plan_snapshot_keeps_the_case_and_the_variant_in_admission(self):
    self.assertIn("sl60_case", plan_snapshot._ADMISSION_FIELDS)
    self.assertIn("geometry_variant", plan_snapshot._ADMISSION_FIELDS)
    match, stop = self.zone("BUY", 90)
    policy = self.helper.policy(match, self.quote("BUY", stop))
    kept = {key: policy.measured[key] for key in plan_snapshot._ADMISSION_FIELDS if key in policy.measured}
    self.assertEqual((kept["sl60_case"], kept["geometry_variant"]), ("b", "g2"))


class WhatIsNotTouchedTests(unittest.TestCase):
  def test_a_scalp_plan_is_identical_with_and_without_the_key(self):
    xau = _instrument_context("XAU", runtime_config)
    parse = rc.parse_entry_risk
    for direction in ("BUY", "SELL"):
      with self.subTest(direction=direction):
        match, spot, _ = scalp.scalp_match(direction, 35)
        shipped = scalp.build(match, spot).to_dict()
        with mock.patch.object(rc, "parse_entry_risk", lambda section: dataclasses.replace(parse(section), case_a="trade")):
          traded = scalp.build(scalp.scalp_match(direction, 35)[0], spot).to_dict()
        self.assertEqual(json.dumps(shipped, sort_keys=True, default=str), json.dumps(traded, sort_keys=True, default=str))
        self.assertIsNotNone(xau)

  def test_the_htf_swing_executor_fixture_is_unchanged(self):
    from tests.swing_support import executor_cases

    fixture = os.path.join(os.path.dirname(__file__), "..", "..", "contracts", "autotrade", "htf-swing-plan.json")
    with open(fixture) as handle:
      self.assertEqual(json.load(handle), executor_cases())


class GuardTests(unittest.TestCase):
  BASE = {"XAU": {"b": {"mean_r": 0.04, "entries": 382}}}

  def cfg(self, baseline=None):
    class Execution:
      geometry_baseline = self.BASE if baseline is None else baseline

    class Cfg:
      execution = Execution()

    return Cfg()

  def rows(self, count, *, start, net=0.1, case="b"):
    return [{"symbol": "XAU", "closed_at": start + i * 3600, "net_r": net, "sl60_case": case} for i in range(count)]

  def test_the_shipped_baseline_is_the_replay_row_of_the_pr(self):
    baseline = guard.baseline_of(runtime_config)
    self.assertEqual(baseline, {"XAU": {"b": guard.Baseline(0.04, 382)}})

  def test_a_bad_baseline_is_a_configuration_error(self):
    for bad in ({"XAU": {"b": {"mean_r": "x", "entries": 3}}}, {"XAU": {"b": {"mean_r": 0.1}}}, {"XAU": {"b": {"mean_r": 0.1, "entries": -1}}}, {"XAU": 5}, "XAU"):
      with self.subTest(bad=bad), self.assertRaises(guard.GeometryBaselineError):
        guard.parse_baseline(bad)
    self.assertEqual(guard.parse_baseline(None), {})

  def test_it_prints_the_count_until_both_thresholds_are_met(self):
    start = NOW - 30 * DAY
    few_old = self.rows(12, start=start)
    self.assertEqual(guard.guard_lines(self.cfg(), few_old, now=NOW)[-1], "XAU: 12 of 30 settled entries, 30 of 21 days")
    many_new = self.rows(40, start=NOW - 10 * DAY)
    self.assertEqual(guard.guard_lines(self.cfg(), many_new, now=NOW)[-1], "XAU: 40 of 30 settled entries, 10 of 21 days")
    self.assertEqual(guard.guard_lines(self.cfg(), [], now=NOW)[-1], "XAU: 0 of 30 settled entries, 0 of 21 days")

  def test_it_prints_live_mean_r_by_case_against_the_replay_row_when_both_are_met(self):
    start = NOW - 30 * DAY
    rows = self.rows(30, start=start, net=0.2) + self.rows(4, start=start + DAY, net=-1.0, case="a")
    text = "\n".join(guard.guard_lines(self.cfg(), rows, now=NOW))
    self.assertIn("XAU case b: live +0.20R over 30 · replay +0.04R over 382", text)
    self.assertIn("XAU case a: live -1.00R over 4 · replay n/a", text)

  def test_no_baseline_means_no_lines(self):
    self.assertEqual(guard.guard_lines(self.cfg({}), self.rows(40, start=NOW - 30 * DAY), now=NOW), [])

  def test_the_sql_reads_only_plans_admitted_under_the_key(self):
    self.assertIn("geometry_variant' = 'g2'", guard.GEOMETRY_SQL)
    self.assertIn("auto_trade_plan_snapshots", guard.GEOMETRY_SQL)

  def test_config_validation_rejects_a_bad_baseline(self):
    from app.core.config import _validate_confirmed_entry

    class Execution:
      geometry_baseline = {"XAU": {"b": {"mean_r": "x", "entries": 3}}}
      confirmed_entry: dict = {}
      confirmed_entry_baseline: dict = {}

    class Cfg:
      execution = Execution()

    with self.assertRaises(ConfigurationError):
      _validate_confirmed_entry(Cfg())


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis is not installed")
class ReconTests(unittest.IsolatedAsyncioTestCase):
  async def test_recon_prints_the_geometry_lines_after_the_day_line(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)

    async def day(start):
      return {"r": 0.0, "n": 0, "usd": 0.0}

    async def rows():
      return [{"symbol": "XAU", "closed_at": NOW - 25 * DAY + i * 3600, "net_r": 0.1, "sl60_case": "b"} for i in range(31)]

    lines = "\n".join(await live_gate.recon_lines(client, now=NOW, loader=day, settled=lambda: _empty(), geometry=rows))
    self.assertIn("XAU geometry (case a refused): live vs replay", lines)
    self.assertIn("XAU case b: live +0.10R over 31 · replay +0.04R over 382", lines)

  async def test_a_failing_guard_never_breaks_the_card(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)

    async def day(start):
      return {"r": 0.0, "n": 0, "usd": 0.0}

    async def broken():
      raise RuntimeError("database down")

    lines = "\n".join(await live_gate.recon_lines(client, now=NOW, loader=day, settled=lambda: _empty(), geometry=broken))
    self.assertIn("Risk tiers", lines)
    self.assertNotIn("XAU geometry", lines)


async def _empty():
  return []


if __name__ == "__main__":
  unittest.main()
