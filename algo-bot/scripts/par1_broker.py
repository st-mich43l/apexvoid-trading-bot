#!/usr/bin/env python3
"""PR-PAR1c: reads the ``ctrader-feed --export-deals`` file (the broker's own deals and orders). Files in, nothing out; the file never enters the repository.

Lanes come from the client order id that opened a position: ``v8:go_opp_…`` (hashed Go ids) go, ``v8:…`` auto (the Python analysis), ``av-manual`` /algo,
anything else is not one of the bot's lanes. One plan is all its legs' positions. Money is ``gross + swap - commission`` of both sides, scaled by each row's
``moneyDigits``; pips are volume-weighted per plan.

  python par1_broker.py --selftest
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

XAU = 41
RELATIVE = 100_000  # cTrader relative stop units per price unit
UTC = dt.timezone.utc


class AccountMix(SystemExit):
  pass


GO_PREFIX = "v8:go_opp_"


def canonical(client_order_id: str) -> str:
  """``plan:leg`` whatever form the executor sent: a Go plan id longer than cTrader allows goes as ``g<base64url of its 32 hash bytes>.<leg>``."""
  if client_order_id.startswith("g") and "." in client_order_id:
    token, leg = client_order_id[1:].split(".", 1)
    if len(token) == 43:
      try:
        return f"{GO_PREFIX}{base64.urlsafe_b64decode(token + '=').hex()}:{leg}"
      except (ValueError, binascii.Error):
        pass
  return client_order_id


def lane_of(client_order_id: str) -> str:
  if client_order_id.startswith("v8:go_opp"):
    return "go"
  if client_order_id.startswith("v8:"):
    return "auto"
  if client_order_id.startswith(("av-manual", "manual:")):
    return "algo"
  return "other"


def plan_key(client_order_id: str, position_id: int) -> str:
  """All legs of one plan, or of one /algo signal (``av-manual:<signal>:<leg>``), share it."""
  if client_order_id.startswith("v8:"):
    return client_order_id.rsplit(":", 1)[0]
  if client_order_id.startswith(("av-manual", "manual:")):
    return ":".join(client_order_id.split(":")[:2])
  return client_order_id or f"pos:{position_id}"


def trading_day(ts: float) -> dt.date:
  """The trading day rolls at 21:00 UTC."""
  return (dt.datetime.fromtimestamp(ts, UTC) + dt.timedelta(hours=3)).date()


def pip_size(symbol_id: int, price: float) -> float:
  return 0.1 if symbol_id == XAU else 0.01 if price > 20 else 0.0001


def load(path: str | Path) -> dict:
  return parse(json.loads(Path(path).read_text(encoding="utf-8")))


def parse(data: dict) -> dict:
  accounts = sorted({row["account_id"] for row in data["deals"] + data["orders"]})
  if len(accounts) != 1:
    raise AccountMix(f"the deals file holds {len(accounts)} accounts {accounts}: one account per study")
  digits = Counter()
  orders = [{**order, "client_order_id": canonical(order["client_order_id"])} for order in data["orders"]]
  opening = {}
  for order in sorted(orders, key=lambda o: o["opened_ms"]):
    if not order["closing"] and order["position_id"]:
      opening.setdefault(order["position_id"], order)
  by_position = defaultdict(list)
  for deal in data["deals"]:
    by_position[deal["position_id"]].append(deal)
  closing_orders = {order["order_id"]: order for order in orders if order["closing"]}

  positions, closes_all = [], []
  for position_id, deals in by_position.items():
    deals.sort(key=lambda d: (d["executed_ms"], d["deal_id"]))
    opens = [d for d in deals if "close" not in d]
    closes = [d for d in deals if "close" in d]

    def money(value: int, row: dict) -> float:
      places = row.get("money_digits", 2)
      digits[places] += 1
      return value / 10**places

    opened = sum(d["filled_volume"] for d in opens)
    open_cost = sum(abs(money(d["commission"], d)) for d in opens)
    out = []
    for deal in closes:
      detail = deal["close"]
      volume = detail["closed_volume"] or deal["filled_volume"]
      commission = abs(money(deal["commission"], deal)) + (open_cost * min(1.0, volume / opened) if opened else 0.0)
      net = money(detail["gross_profit"], detail) + money(detail["swap"], detail) - commission
      order = closing_orders.get(deal["order_id"])
      row = {
        "ts": deal["executed_ms"] / 1000, "entry": detail["entry_price"], "exit": deal["price"], "volume": volume, "net": net,
        "gross": money(detail["gross_profit"], detail), "swap": money(detail["swap"], detail), "commission": commission,
        "balance": money(detail["balance"], detail) if "balance" in detail else None, "order_type": order["type"] if order else "",
      }
      out.append(row)
      closes_all.append(row)
    if not out:
      continue
    order = opening.get(position_id)
    client = (order or {}).get("client_order_id", "")
    side = opens[0]["side"] if opens else ("SELL" if closes[0]["side"] == "BUY" else "BUY")
    positions.append({
      "position_id": position_id, "symbol_id": deals[0]["symbol_id"], "direction": side, "client_order_id": client, "lane": lane_of(client),
      "plan_id": plan_key(client, position_id),
      "leg": client.rsplit(":", 1)[1] if client.count(":") >= 2 else "", "opened": (opens[0]["executed_ms"] / 1000) if opens else out[0]["ts"],
      "volume": opened or sum(c["volume"] for c in out), "closing": out,
    })
  return {"account_id": accounts[0], "money_digits": dict(digits), "positions": positions, "orders": orders, "closes": closes_all,
          "from": data.get("from"), "to": data.get("to")}


def entry_orders(broker: dict) -> dict[str, list[dict]]:
  plans = defaultdict(list)
  for order in broker["orders"]:
    if not order["closing"] and order["client_order_id"].startswith("v8:"):
      plans[order["client_order_id"].rsplit(":", 1)[0]].append(order)
  return plans


def plan_stop(orders: list[dict]) -> float | None:
  """The plan's absolute stop from the relative stops the executor sent: a resting limit's is exact (declared price), a market leg's is off its fill."""
  for wanted in ("Limit", "Market"):
    for order in sorted(orders, key=lambda o: o["client_order_id"], reverse=True):
      price = order.get("limit_price") if wanted == "Limit" else order.get("execution_price")
      if order["type"] == wanted and price is not None and "relative_stop_loss" in order:
        sign = 1 if order["side"] == "BUY" else -1
        return round(price - sign * order["relative_stop_loss"] / RELATIVE, 3)
  return None


def plans(broker: dict) -> list[dict]:
  """One row per (lane, plan, symbol), dated by its first fill."""
  sent = entry_orders(broker)
  grouped = defaultdict(list)
  for position in broker["positions"]:
    grouped[(position["lane"], position["plan_id"], position["symbol_id"])].append(position)
  rows = []
  for (lane, plan_id, symbol_id), positions in grouped.items():
    positions.sort(key=lambda p: p["opened"])
    direction = positions[0]["direction"]
    sign = 1 if direction == "BUY" else -1
    closes = [(p, c) for p in positions for c in p["closing"]]
    volume = sum(c["volume"] for _, c in closes)
    size = pip_size(symbol_id, closes[0][1]["entry"])
    move = sum(c["volume"] * (c["exit"] - c["entry"]) * sign for _, c in closes)
    orders = sent.get(plan_id, [])
    stop = plan_stop(orders) if orders else None
    risked = sum(c["volume"] * abs(c["entry"] - stop) for _, c in closes) if stop is not None else 0.0
    booked = sum(1 for _, c in closes if c["order_type"] == "Market" and (c["exit"] - c["entry"]) * sign > 0)
    stopped = any(c["order_type"] == "StopLossTakeProfit" for _, c in closes)
    outcome = ("tp_then_stop" if booked else "stop") if stopped else "all_targets" if booked else "closed_at_market"
    moved = sum(c["volume"] * abs(c["exit"] - c["entry"]) for _, c in closes)
    money_per_unit = sum(abs(c["gross"]) for _, c in closes if c["exit"] != c["entry"]) / moved if moved else None  # price-unit money of one volume unit
    rows.append({
      "gross": sum(c["gross"] for _, c in closes), "swap": sum(c["swap"] for _, c in closes), "commission": sum(c["commission"] for _, c in closes),
      "risked_units": risked, "money_per_unit": money_per_unit, "targets_booked": booked,
      "lane": lane, "plan_id": plan_id, "symbol_id": symbol_id, "direction": direction, "opened": positions[0]["opened"],
      "sent": min((o["opened_ms"] for o in orders), default=positions[0]["opened"] * 1000) / 1000, "closed": max(c["ts"] for _, c in closes),
      "entry": positions[0]["closing"][0]["entry"], "stop": stop, "legs": sorted(p["leg"] for p in positions),
      "pips": move / volume / size, "net": sum(c["net"] for _, c in closes), "r": move / risked if risked else None, "outcome": outcome,
      "volume": sum(p["volume"] for p in positions),
    })
  return sorted(rows, key=lambda r: r["opened"])


def cash_movements(broker: dict) -> tuple[list[dict], float]:
  """Balance changes no closing deal explains (deposits, withdrawals), from the chain ``balance_after - net = previous balance``. Returns (moves, residual)."""
  groups = defaultdict(list)
  for close in broker["closes"]:
    if close["balance"] is not None:
      groups[close["ts"]].append(close)
  previous, first, moves = None, None, []
  for ts in sorted(groups):
    rest = list(groups[ts])
    while rest:
      hit = next((c for c in rest if previous is not None and abs(c["balance"] - c["net"] - previous) < 0.02), None)
      if hit is None:
        afters = [c["balance"] for c in rest]
        hit = next((c for c in rest if not any(abs(c["balance"] - c["net"] - a) < 0.02 for a in afters if a != c["balance"])), rest[0])
        if previous is not None and abs(hit["balance"] - hit["net"] - previous) > 1:
          moves.append({"ts": hit["ts"], "from": previous, "to": hit["balance"] - hit["net"], "amount": hit["balance"] - hit["net"] - previous})
      if first is None:
        first = hit["balance"] - hit["net"]
      rest.remove(hit)
      previous = hit["balance"]
  if previous is None:
    return [], 0.0
  total = sum(c["net"] for group in groups.values() for c in group)
  return moves, first + total + sum(m["amount"] for m in moves) - previous


def selftest() -> None:
  def order(oid: int, position: int, client: str, kind: str, closing: bool = False, **extra) -> dict:
    return {"account_id": 1, "order_id": oid, "position_id": position, "symbol_id": 41, "side": "BUY", "opened_ms": 1000 * oid, "client_order_id": client,
            "type": kind, "closing": closing, **extra}

  def deal(did: int, oid: int, position: int, price: float, volume: int, commission: int, close: dict | None = None) -> dict:
    row = {"account_id": 1, "deal_id": did, "order_id": oid, "position_id": position, "symbol_id": 41, "side": "SELL" if close else "BUY",
           "filled_volume": volume, "executed_ms": 1000 * did, "price": price, "commission": commission, "money_digits": 2}
    if close:
      row["close"] = {"entry_price": 4000.0, "gross_profit": close["gross"], "swap": 0, "closed_volume": volume, "balance": close["balance"], "money_digits": 2}
    return row

  data = {
    "orders": [order(1, 10, "v8:abc:L1", "Market", relative_stop_loss=500_000, execution_price=4000.0), order(2, 10, "", "Market", closing=True),
               order(3, 10, "", "StopLossTakeProfit", closing=True)],
    "deals": [deal(1, 1, 10, 4000.0, 200, -12), deal(2, 2, 10, 4005.0, 100, -6, {"gross": 500, "balance": 100_488}),
              deal(3, 3, 10, 4000.0, 100, -6, {"gross": 0, "balance": 600_476})],
  }
  broker = parse(data)
  row = plans(broker)[0]
  assert broker["account_id"] == 1 and row["lane"] == "auto" and row["plan_id"] == "v8:abc" and row["stop"] == 3995.0
  assert round(row["net"], 2) == 4.76 and round(row["pips"], 2) == 25.0 and round(row["r"], 2) == 0.5 and row["outcome"] == "tp_then_stop"
  moves, residual = cash_movements(broker)
  assert len(moves) == 1 and round(moves[0]["amount"], 2) == 5000.0 and abs(residual) < 0.02
  assert [lane_of(x) for x in ("v8:go_opp_1:L1", "v8:ff:L1", "av-manual:3:0", "ctm-1")] == ["go", "auto", "algo", "other"]
  assert plan_key("av-manual:376:1", 5) == "av-manual:376" and plan_key("v8:ff:L2", 5) == "v8:ff" and plan_key("", 5) == "pos:5"
  go = canonical("g" + base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=") + ".L2")
  assert go == "v8:go_opp_" + bytes(range(32)).hex() + ":L2" and lane_of(go) == "go" and canonical("gold") == "gold"
  assert trading_day(dt.datetime(2026, 9, 1, 21, 0, tzinfo=UTC).timestamp()) == dt.date(2026, 9, 2)
  try:
    parse({"orders": [], "deals": [data["deals"][0], data["deals"][0] | {"account_id": 2}]})
    raise AssertionError("two accounts must fail")
  except AccountMix:
    pass
  print("selftest ok")


if __name__ == "__main__":
  if "--selftest" in sys.argv:
    selftest()
  else:
    sys.exit(__doc__)
