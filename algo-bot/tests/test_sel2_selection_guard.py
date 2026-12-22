"""PR-SEL2 (22 Dec 2026): the live guard of the setup-selection rules on ``/recon``: a report, and one message to the owner, nothing else.

Run from ``algo-bot``:  ``python -m unittest tests.test_sel2_selection_guard``.
"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import live_gate  # noqa: E402
from app.autotrade import selection_guard as guard  # noqa: E402
from app.core.config import ConfigurationError, _validate_confirmed_entry, runtime_config  # noqa: E402

try:
  import fakeredis.aioredis as fake_aioredis  # noqa: E402

  HAVE_FAKEREDIS = True
except Exception:  # pragma: no cover - the Redis-backed case needs fakeredis
  HAVE_FAKEREDIS = False

NOW = 1_800_000_000.0
DAY = 86400

SECTION = {
  "R1": {"label": "location", "strategies": ["supply", "demand"], "kept_baseline": {"mean_r": -0.09, "entries": 238}, "pre_baseline": {"mean_r": -0.10, "entries": 327},
         "refused_replay": {"mean_r": -0.20, "entries": 161}},
  "R3": {"label": "departure", "strategies": ["order_block"], "kept_baseline": {"mean_r": 0.23, "entries": 14}, "pre_baseline": {"mean_r": -0.15, "entries": 59},
         "refused_replay": {"mean_r": -0.14, "entries": 121}},
}


def cfg(section=SECTION):
  class Execution:
    selection_rules = section

  class Cfg:
    execution = Execution()

  return Cfg()


def trades(strategy, count, *, net, start):
  return [{"strategy_id": strategy, "symbol": "XAU", "closed_at": start + i * 3600, "net_r": net, "group_id": f"g{strategy}{i}"} for i in range(count)]


class RuleTests(unittest.TestCase):
  def test_the_shipped_rows_are_the_three_sel1_rules(self):
    rules = guard.rules_of(runtime_config)
    self.assertEqual(sorted(rules), ["R1", "R2", "R3"])
    self.assertEqual(rules["R1"].strategies, ("supply", "demand", "order_block", "fvg"))
    self.assertEqual(rules["R2"].strategies, ("fvg",))
    self.assertEqual(rules["R3"].strategies, ("order_block",))
    for rule in rules.values():
      self.assertLess(rule.refused.mean_r, rule.kept.mean_r, f"{rule.rule_id}: the refused side must be worse than the kept side, or the rule is not worth shipping")

  def test_a_bad_section_is_a_configuration_error(self):
    bad_rows = (
      {"R1": {**SECTION["R1"], "strategies": ["ifvg"]}},
      {"R1": {**SECTION["R1"], "strategies": []}},
      {"R1": {**SECTION["R1"], "kept_baseline": {"mean_r": "x", "entries": 3}}},
      {"R1": {**SECTION["R1"], "pre_baseline": {"mean_r": 0.1}}},
      {"R1": {**SECTION["R1"], "refused_replay": {"mean_r": 0.1, "entries": -1}}},
      {"R1": {**SECTION["R1"], "label": ""}},
      {"R1": {**SECTION["R1"], "surprise": 1}},
      {"R1": 5},
      "R1",
    )
    for bad in bad_rows:
      with self.subTest(bad=bad), self.assertRaises(guard.SelectionRulesError):
        guard.parse_rules(bad)
    self.assertEqual(guard.parse_rules(None), {})

  def test_config_validation_rejects_a_bad_section(self):
    class Execution:
      selection_rules = {"R1": {"label": "x", "strategies": ["ifvg"]}}
      geometry_baseline = None
      confirmed_entry: dict = {}
      confirmed_entry_baseline: dict = {}

    class Cfg:
      execution = Execution()

    with self.assertRaises(ConfigurationError):
      _validate_confirmed_entry(Cfg())

  def test_only_trades_of_the_rules_strategies_since_their_version_count(self):
    rule = guard.rules_of(cfg())["R1"]
    rows = trades("supply", 3, net=0.5, start=NOW - 10 * DAY) + trades("demand", 2, net=-1.0, start=NOW - 10 * DAY) + trades("order_block", 9, net=9.0, start=NOW - 10 * DAY)
    starts = {"supply": int(NOW - 5 * DAY), "demand": 0}
    self.assertEqual(sorted(guard.live_trades(rule, rows, starts)), [-1.0, -1.0], "supply's trades are older than its version; order_block is not this rule's")
    starts["supply"] = int(NOW - 11 * DAY)
    self.assertEqual(len(guard.live_trades(rule, rows, starts)), 5)

  def test_the_verdict_waits_for_thirty_trades_and_needs_a_mean_above_the_baseline(self):
    rule = guard.rules_of(cfg())["R1"]
    self.assertEqual(guard.verdict(rule, [5.0] * 29), "waiting")
    self.assertEqual(guard.verdict(rule, [-0.05] * 30), "better")
    self.assertEqual(guard.verdict(rule, [-0.10] * 30), "not_better", "a mean equal to the pre-deploy baseline is not better")
    self.assertEqual(guard.verdict(rule, [-0.5] * 30), "not_better")

  def test_the_line_prints_live_beside_the_sel1_and_replay_rows(self):
    rule = guard.rules_of(cfg())["R3"]
    waiting = guard.rule_line(rule, [0.3] * 4)
    self.assertIn("R3 departure: live kept +0.30R over 4 (below 30 trades)", waiting)
    self.assertIn("SEL1 kept +0.23R over 14", waiting)
    self.assertIn("pre -0.15R over 59", waiting)
    self.assertIn("refused (replay, never traded) -0.14R over 121", waiting)
    self.assertNotIn("⚠️", waiting)
    self.assertIn("⚠️ NOT better than the pre-deploy -0.15R over 59", guard.rule_line(rule, [-0.4] * 30))
    self.assertIn("live kept n/a over 0", guard.rule_line(rule, []))


@unittest.skipUnless(HAVE_FAKEREDIS, "fakeredis is not installed")
class GuardTests(unittest.IsolatedAsyncioTestCase):
  async def test_no_rules_no_lines(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)
    self.assertEqual(await guard.guard_lines(client, cfg({}), [], now=NOW), [])

  async def test_the_owner_is_told_once_per_rule_and_version_set(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)
    said: list[str] = []

    async def notify(text):
      said.append(text)

    async def started(strategy):
      return int(NOW - 20 * DAY)

    rows = trades("order_block", 30, net=-0.4, start=NOW - 10 * DAY) + trades("supply", 40, net=0.3, start=NOW - 10 * DAY)
    first = "\n".join(await guard.guard_lines(client, cfg(), rows, now=NOW, versions=started, notify=notify))
    again = "\n".join(await guard.guard_lines(client, cfg(), rows, now=NOW + 60, versions=started, notify=notify))
    self.assertIn("R3 departure: live kept -0.40R over 30 ⚠️ NOT better", first)
    self.assertIn("R1 location: live kept +0.30R over 40", first)
    self.assertNotIn("R1 location: live kept +0.30R over 40 ⚠️", first)
    self.assertEqual(first.count("⚠️"), 1)
    self.assertEqual(again.count("⚠️"), 1, "the card keeps flagging")
    self.assertEqual(len(said), 1, "the owner is messaged once")
    self.assertIn("R3", said[0])
    self.assertIn("Report only", said[0])

    async def next_version(strategy):
      return int(NOW - 5 * DAY)

    await guard.guard_lines(client, cfg(), trades("order_block", 30, net=-0.4, start=NOW - 4 * DAY), now=NOW + 120, versions=next_version, notify=notify)
    self.assertEqual(len(said), 2, "a new version of the strategy re-arms the message")

  async def test_a_failing_message_never_breaks_the_report(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)

    async def notify(text):
      raise RuntimeError("telegram down")

    async def started(strategy):
      return 0

    lines = await guard.guard_lines(client, cfg(), trades("order_block", 30, net=-0.4, start=NOW - DAY), now=NOW, versions=started, notify=notify)
    self.assertTrue(any("NOT better" in line for line in lines))

  async def test_recon_prints_the_rules_after_the_day_line_and_a_failure_never_breaks_the_card(self):
    client = fake_aioredis.FakeRedis(decode_responses=True)

    async def day(start):
      return {"r": 0.0, "n": 0, "usd": 0.0}

    async def settled():
      return trades("supply", 3, net=0.1, start=NOW - DAY)

    async def nothing():
      return []

    lines = "\n".join(await live_gate.recon_lines(client, now=NOW, loader=day, settled=settled, geometry=nothing))
    self.assertIn("Setup-selection rules (live vs SEL1 / replay)", lines)
    self.assertIn("R1 location against (supply, demand, order_block, fvg): live kept +0.10R over 3", lines)

    async def broken():
      raise RuntimeError("database down")

    lines = "\n".join(await live_gate.recon_lines(client, now=NOW, loader=day, settled=broken, geometry=nothing))
    self.assertIn("Risk tiers", lines)
    self.assertNotIn("Setup-selection rules", lines)


if __name__ == "__main__":
  unittest.main()
