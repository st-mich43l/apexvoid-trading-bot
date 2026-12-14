# Broker settlement and balance reconciliation (ACC1)

Every closed position is booked from the broker's own closing deal, and every trading day the books are set against the broker balance.

## The defect this fixes

`cTrader.OpenAPI.Net` 1.4.4 cannot decode `ProtoOADealListByPositionIdRes` or `ProtoOAOrderListRes`: its `MessageFactory` returns nothing for them and the client passes the raw
`ProtoMessage` on. The executor waited for a typed reply that never came, so **every** deal-by-position and order-history lookup timed out (164 of 164 close lookups and 17,365 order
lookups over 7-11 Dec 2026). Exits were booked from estimates, and resting orders that filled and closed between two polls were never found at all.
`CTraderOpenApiFeedClient.Translate` decodes both types.

## How a close is booked

| `exit_source` | meaning |
|---|---|
| `broker_deal` | the price is the broker's (deal or execution), and after settlement the money too |
| `estimated_quote` | no deal yet: the live executable quote, **never the stop price**, past the stop included |
| `estimated_stop` | no deal and no quote |
| `runtime_reconcile` | the Algo Bot booked the row from the retained runtime |

Every closed position (and every resting order that vanishes with a reserved position id) goes into the executor's settlement queue
(`execution:deal_settlement_queue`, survives a restart). One lookup per loop, never while another request holds the broker slot, each with the 2 s deal-list timeout; retries at
10 s, 30 s, 2 min, 10 min, 30 min, then hourly for 24 h. A settled position publishes `position_close_settled` (exit, gross, commission of both sides, swap, net, balance after,
booked exit, slippage); after 24 h without a deal, `position_close_settlement_failed` and the row stays an estimate.

The Algo Bot keeps each position in `auto_trade_position_settlements` and, once all of a group's positions are in, writes `real_exit_price`, `gross_usd`, `commission_usd`,
`swap_usd`, `net_usd`, `stop_slippage_pips`, `balance_after_usd`, `settled_at`, `exit_source = broker_deal`, and recomputes `realized_pips` / `net_r` from the real exit
(`correction_source = deal_settlement`). `result_pips` is never touched. A closed group with no row (a plan the books lost) gets one.

## Settling past closes

After the executor and the Algo Bot are both deployed:

```
docker compose exec algo-bot python scripts/settle_history.py --since 2026-12-07
```

It asks the executor (`settle_history` on the owner command stream) to read the deal history since that date and prints, per trading day, the books before, the settled net, the
broker balance change and the gap. Safe to repeat: figures are keyed by position id. A position whose plan cannot be traced is stored as `unattributed:<position>`.

## Daily reconciliation

At the 21:00 UTC roll (and on `/recon`) the balance change from the executor snapshot (refreshed every 60 s) is compared with the settled net of every stream. A gap above
`recon.alert_usd` (20), or a group still estimated 24 h after closing, is sent to the owner and counted in `recon_gap_alert`. Deposits and withdrawals are **not** visible to the
snapshot and appear as gap.

## Metrics (`auto_trade:metrics:{SYMBOL}`)

`close_exit_source:{source}`, `deal_settlement:{settled|retry|failed}`, `stop_slippage_pips_sum`, `stop_slippage_count`, `recon_gap_alert`.
