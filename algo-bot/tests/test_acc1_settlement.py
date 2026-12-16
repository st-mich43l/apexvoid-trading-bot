"""ACC1: every closed group carries the broker's real exit, commission and swap, and the books reconcile to the balance.

The database cases run against a real Postgres when ``ACC1_TEST_DSN`` is set (CI provides one); the rest always run.
Run from ``algo-bot``:  ``python -m unittest tests.test_acc1_settlement``.
"""
from __future__ import annotations

import json
import os
import unittest
from unittest import mock

os.environ.setdefault(
  "APEXVOID_CONFIG_FILE",
  os.path.join(os.path.dirname(__file__), "..", "..", "config", "apexvoid.demo.yml"),
)

from app.autotrade import recon  # noqa: E402
from app.persistence import settlement_store, store  # noqa: E402
from scripts import settle_history  # noqa: E402

DSN = os.environ.get("ACC1_TEST_DSN")
DEC10 = 1796860800  # 2026-12-10 00:00 UTC


def settled(position_id, group="v8:go_opp_acc1", *, direction="BUY", entry=4300.0, exit=4290.4, stop=4295.0, volume=600, gross=-57.6, net=-57.95,
            balance=1442.05, at=DEC10 + 13 * 3600, group_positions=(1001,), stream="algo_auto", stop_slip=46.0):
  return {
    "type": "position_close_settled", "timestamp": at + 30, "group_id": group, "candidate_id": group, "position_id": position_id, "symbol": "XAU",
    "direction": direction, "stream": stream, "price": exit, "volume": volume, "leg_entry_price": entry, "stop_loss": stop, "exit_source": "broker_deal",
    "deal_ids": "9001", "gross_usd": gross, "commission_usd": -0.35, "swap_usd": 0.0, "net_usd": net, "balance_after_usd": balance,
    "booked_exit_price": 4295.0, "slippage_pips": 46.0, "stop_slippage_pips": stop_slip, "pip_size": 0.1, "deal_timestamp": at,
    "group_position_ids": list(group_positions),
  }


class PureTests(unittest.TestCase):
  def test_a_runtime_reconciled_close_is_marked_as_an_estimate(self):
    runtime = {
      "Symbol": "XAU", "Direction": "BUY", "Stage": "closed", "GroupStage": "closed", "TerminalReason": "group_stop_loss", "GroupWeightedFillPrice": 4300.0,
      "CurrentStop": 4295.0, "Legs": [{"LegId": "L1", "BrokerPositionId": 1001, "Stage": "closed"}], "RemainingVolume": 0,
    }
    event = store.close_event_from_plan_runtime("v8:x", runtime)
    self.assertEqual(event["exit_source"], "runtime_reconcile")

  def test_the_group_takes_the_volume_weighted_exit_summed_money_and_r_over_the_weighted_risk(self):
    rows = [
      settlement_store.parse_settlement(settled(1001, volume=600, exit=4290.4, net=-57.95, gross=-57.6)),
      settlement_store.parse_settlement(settled(1002, volume=200, entry=4301.0, exit=4296.0, net=-10.1, gross=-10.0, at=DEC10 + 13 * 3600 + 5)),
    ]
    group = settlement_store.aggregate(rows)
    self.assertAlmostEqual(group["real_exit_price"], (4290.4 * 600 + 4296.0 * 200) / 800, places=6)
    self.assertAlmostEqual(group["net_usd"], -68.05)
    self.assertAlmostEqual(group["realized_pips"], (-96.0 * 600 + -50.0 * 200) / 800, places=4)
    self.assertAlmostEqual(group["weighted_risk_pips"], (50.0 * 600 + 60.0 * 200) / 800, places=4)
    self.assertAlmostEqual(group["net_r"], group["realized_pips"] / group["weighted_risk_pips"], places=5)

  def test_recon_flags_a_25_dollar_gap_and_passes_a_5_dollar_one(self):
    config = recon.ReconSettings(alert_usd=20)
    base = {"rows_unsettled": 0}
    self.assertTrue(recon.needs_alert({**base, "gap": 25.0}, config))
    self.assertTrue(recon.needs_alert({**base, "gap": -25.0}, config))
    self.assertFalse(recon.needs_alert({**base, "gap": 5.0}, config))
    self.assertTrue(recon.needs_alert({"gap": 0.0, "rows_unsettled": 1}, config))

  def test_the_card_states_results_the_house_way(self):
    text = recon.card("2026-12-10", {
      "balance_open": 1534.59, "balance_close": 1319.16, "broker_delta": -215.43, "recorded_delta": -86.1, "gap": -129.33, "rows_estimated": 1,
      "rows_unsettled": 1, "unattributed": 0, "unsettled": [{"group_id": "manual:73:0", "setup_type": "Manual Algo", "realized_pips": -42.0}],
    }, recon.ReconSettings())
    self.assertIn("Result: 42 pips loss", text)
    self.assertNotIn("+42 pips", text)
    self.assertIn("−$129.33", text)

  def test_the_roll_is_21_utc(self):
    self.assertEqual(recon.day_label(recon.last_roll(DEC10 + 20 * 3600)), "2026-12-09")
    self.assertEqual(recon.day_label(recon.last_roll(DEC10 + 21 * 3600)), "2026-12-10")
    self.assertEqual(settle_history.trading_day(DEC10 + 20 * 3600), "2026-12-10")
    self.assertEqual(settle_history.trading_day(DEC10 + 22 * 3600), "2026-12-11")

  def test_a_bad_recon_section_fails_loading(self):
    for bad in ({"alert_usd": 0}, {"alert_usd": "20"}, {"alert_usd": True}, {"alert": 20}):
      with self.subTest(bad=bad), self.assertRaises(recon.ReconConfigError):
        recon.parse_recon(bad)
    self.assertEqual(recon.parse_recon(None).alert_usd, 20.0)

  def test_settle_history_summary_is_the_same_on_a_second_run(self):
    rows = [settlement_store.parse_settlement(settled(1001)), settlement_store.parse_settlement(settled(1002, net=-10.0, balance=1432.05, at=DEC10 + 14 * 3600))]
    before = {"2026-12-10": {"rows": 1, "pips": -50.0}}
    first = settle_history.summarise(before, rows)
    self.assertEqual(first, settle_history.summarise(before, list(reversed(rows))))
    day = first[0]
    self.assertAlmostEqual(day["net_after"], -67.95)
    self.assertAlmostEqual(day["broker_delta"], -67.95)  # balance before the first deal to balance after the last
    self.assertAlmostEqual(day["gap"], 0.0)
    self.assertIn("total: net $-67.95", settle_history.render(first))


@unittest.skipUnless(DSN, "set ACC1_TEST_DSN to run the database cases")
class DatabaseTests(unittest.IsolatedAsyncioTestCase):
  async def asyncSetUp(self):
    import asyncpg

    await store.close_pool()
    store._pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
    await store.init_db()
    async with store._connect() as db:
      await db.execute("TRUNCATE auto_trade_results, auto_trade_fills, auto_trade_position_settlements, daily_balance_recon")
    self.redis = mock.patch.object(settlement_store, "_count_slippage", mock.AsyncMock())
    self.redis.start()
    # GATE1 recomputes the risk tiers after a settlement; these cases have no Redis.
    self.gate = mock.patch.object(store, "_refresh_live_gate", mock.AsyncMock())
    self.gate.start()

  async def asyncTearDown(self):
    self.gate.stop()
    self.redis.stop()
    await store.close_pool()

  async def seed(self, group="v8:go_opp_acc1", *, stream="algo_auto", result_pips=36.0):
    async with store._connect() as db:
      await db.execute(
        "INSERT INTO auto_trade_fills (position_id, group_id, trade_key, trade_stream, symbol, direction, entry_price, stop_pips, volume, filled_at) "
        "VALUES (1001, $1, 'k', $2, 'XAU', 'BUY', 4300.0, 50.0, 600, $3)", group, stream, DEC10 + 12 * 3600,
      )
      await db.execute(
        "INSERT INTO auto_trade_results (group_id, trade_key, trade_stream, result_pips, closed_at, realized_pips, weighted_risk_pips, net_r, exit_source) "
        "VALUES ($1, 'k', $2, $3, $4, -50.0, 50.0, -1.0, 'estimated_quote')", group, stream, result_pips, DEC10 + 13 * 3600,
      )

  async def row(self, group="v8:go_opp_acc1"):
    async with store._connect() as db:
      return await db.fetchrow("SELECT * FROM auto_trade_results WHERE group_id = $1", group)

  async def test_a_settlement_updates_pips_r_and_money_and_leaves_result_pips_alone(self):
    await self.seed()
    await store.record_auto_trade_event(settled(1001))
    row = await self.row()
    self.assertEqual(row["exit_source"], "broker_deal")
    self.assertAlmostEqual(row["real_exit_price"], 4290.4)
    self.assertAlmostEqual(row["realized_pips"], -96.0)
    self.assertAlmostEqual(row["net_r"], -1.92)
    self.assertAlmostEqual(row["net_usd"], -57.95)
    self.assertAlmostEqual(row["commission_usd"], -0.35)
    self.assertAlmostEqual(row["balance_after_usd"], 1442.05)
    self.assertAlmostEqual(row["stop_slippage_pips"], 46.0)
    self.assertEqual(row["result_pips"], 36.0)
    self.assertEqual(row["correction_source"], "deal_settlement")
    # delivered again: nothing moves
    await store.record_auto_trade_event(settled(1001))
    again = await self.row()
    self.assertEqual(again["net_r"], row["net_r"])
    async with store._connect() as db:
      self.assertEqual(await db.fetchval("SELECT count(*) FROM auto_trade_position_settlements"), 1)

  async def test_a_group_waits_for_every_position_before_it_is_marked_broker_deal(self):
    await self.seed()
    await store.record_auto_trade_event(settled(1001, group_positions=(1001, 1002)))
    self.assertEqual((await self.row())["exit_source"], "estimated_quote")
    await store.record_auto_trade_event(settled(1002, group_positions=(1001, 1002), volume=200, entry=4301.0, exit=4296.0, net=-10.1, gross=-10.0))
    row = await self.row()
    self.assertEqual(row["exit_source"], "broker_deal")
    self.assertAlmostEqual(row["net_usd"], -68.05)

  async def test_a_plan_the_books_never_knew_closed_gets_its_row_from_the_broker(self):
    await store.record_auto_trade_event(settled(45337784, group="manual:73:0", direction="SELL", entry=3812.0, exit=3823.0, stop=3816.0, stream="algo_manual",
                                                group_positions=(45337784,)))
    row = await self.row("manual:73:0")
    self.assertEqual((row["trade_stream"], row["exit_source"], row["direction"]), ("algo_manual", "broker_deal", "SELL"))
    self.assertAlmostEqual(row["realized_pips"], -110.0)

  async def test_an_unattributed_position_counts_in_the_recon_but_makes_no_trade_row(self):
    await store.record_auto_trade_event(settled(7, group="unattributed:7", group_positions=(7,), net=-12.0))
    self.assertIsNone(await self.row("unattributed:7"))
    async with store._connect() as db:
      self.assertEqual(await db.fetchval("SELECT count(*) FROM auto_trade_position_settlements"), 1)

  async def test_the_daily_recon_writes_the_day_and_alerts_only_on_a_gap(self):
    await self.seed()
    await store.record_auto_trade_event(settled(1001, net=-57.95))

    class Redis:
      def __init__(self, balance):
        self.balance, self.metrics = balance, []

      async def get(self, key):
        return json.dumps({"account_balance": self.balance, "updated_at": DEC10 + 21 * 3600 + 30})

      async def hincrby(self, key, name, amount):
        self.metrics.append(name)

    sent: list[str] = []

    async def send(text):
      sent.append(text)

    async with store._connect() as db:
      await db.execute(
        "INSERT INTO daily_balance_recon (day, roll_at, balance_close, recorded_delta, rows_estimated, rows_unsettled, created_at) "
        "VALUES ('2026-12-09', $1, 1500.0, 0, 0, 0, 0)", DEC10 - 3 * 3600,
      )
    result = await recon.run_daily(Redis(1437.05), now=DEC10 + 21 * 3600 + 60, send=send)  # moved -62.95 against -57.95 recorded: 5 dollars
    self.assertAlmostEqual(result["gap"], -5.0)
    self.assertEqual(sent, [])
    redis = Redis(1417.05)  # 25 dollars unexplained
    result = await recon.run_daily(redis, now=DEC10 + 21 * 3600 + 60, send=send)
    self.assertAlmostEqual(result["gap"], -25.0)
    self.assertEqual(len(sent), 1)
    self.assertIn("recon_gap_alert", redis.metrics)


if __name__ == "__main__":
  unittest.main()
