"""ACC1: the broker's real exit, commission and swap on every closed position, rolled up onto the group's result row.

The executor publishes one ``position_close_settled`` per position from the closing deal. Each is kept in ``auto_trade_position_settlements`` (keyed by
position id, so a re-delivery or a re-run of ``settle_history`` changes nothing) and, once every broker position of the group has its settlement, the
group's row in ``auto_trade_results`` takes the real exit, the money, ``realized_pips`` / ``net_r`` recomputed from the real exit (same definition as
``result_accounting``: volume-weighted pips over volume-weighted initial risk, fill to the original stop) and ``exit_source = 'broker_deal'``.
``result_pips`` (the highest TP archived, the owner's journal figure) is never touched.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

from app.core.symbols import pip_for

log = logging.getLogger(__name__)

BROKER_DEAL = "broker_deal"
RUNTIME_RECONCILE = "runtime_reconcile"
EXIT_SOURCES = frozenset({BROKER_DEAL, "estimated_quote", "estimated_stop", RUNTIME_RECONCILE})
CORRECTION_SOURCE = "deal_settlement"

RESULT_COLUMNS = (
  ("exit_source", "TEXT"),
  ("real_exit_price", "DOUBLE PRECISION"),
  ("gross_usd", "DOUBLE PRECISION"),
  ("commission_usd", "DOUBLE PRECISION"),
  ("swap_usd", "DOUBLE PRECISION"),
  ("net_usd", "DOUBLE PRECISION"),
  ("stop_slippage_pips", "DOUBLE PRECISION"),
  ("balance_after_usd", "DOUBLE PRECISION"),
  ("settled_at", "BIGINT"),
)


async def ensure_schema(db) -> None:
  for name, kind in RESULT_COLUMNS:
    await db.execute(f"ALTER TABLE auto_trade_results ADD COLUMN IF NOT EXISTS {name} {kind}")
  await db.execute(
    """
    CREATE TABLE IF NOT EXISTS auto_trade_position_settlements (
      position_id        BIGINT PRIMARY KEY,
      group_id           TEXT   NOT NULL,
      trade_stream       TEXT   NOT NULL,
      symbol             TEXT   NOT NULL,
      direction          TEXT,
      deal_ids           TEXT,
      entry_price        DOUBLE PRECISION,
      exit_price         DOUBLE PRECISION NOT NULL,
      volume             BIGINT NOT NULL,
      stop_price         DOUBLE PRECISION,
      pip_size           DOUBLE PRECISION NOT NULL,
      gross_usd          DOUBLE PRECISION,
      commission_usd     DOUBLE PRECISION,
      swap_usd           DOUBLE PRECISION,
      net_usd            DOUBLE PRECISION,
      balance_after_usd  DOUBLE PRECISION,
      booked_exit_price  DOUBLE PRECISION,
      slippage_pips      DOUBLE PRECISION,
      stop_slippage_pips DOUBLE PRECISION,
      closed_at          BIGINT NOT NULL,
      settled_at         BIGINT NOT NULL
    )
    """
  )
  await db.execute("CREATE INDEX IF NOT EXISTS idx_position_settlements_group ON auto_trade_position_settlements(group_id)")
  await db.execute("CREATE INDEX IF NOT EXISTS idx_position_settlements_closed ON auto_trade_position_settlements(closed_at)")
  await db.execute(
    """
    CREATE TABLE IF NOT EXISTS daily_balance_recon (
      day            TEXT PRIMARY KEY,
      roll_at        BIGINT NOT NULL,
      balance_open   DOUBLE PRECISION,
      balance_close  DOUBLE PRECISION,
      broker_delta   DOUBLE PRECISION,
      recorded_delta DOUBLE PRECISION NOT NULL,
      gap            DOUBLE PRECISION,
      rows_estimated INTEGER NOT NULL,
      rows_unsettled INTEGER NOT NULL,
      created_at     BIGINT NOT NULL
    )
    """
  )


def _number(value: Any) -> float | None:
  if value is None or isinstance(value, bool):
    return None
  try:
    out = float(value)
  except (TypeError, ValueError):
    return None
  return out if math.isfinite(out) else None


def parse_settlement(event: dict) -> dict | None:
  """The settlement row of one event, or None when it carries no usable deal."""
  position_id = event.get("position_id")
  group_id = str(event.get("group_id") or event.get("candidate_id") or "").strip()
  exit_price, volume = _number(event.get("price")), _number(event.get("volume"))
  if position_id is None or not group_id or exit_price is None or not volume or volume <= 0:
    return None
  symbol = str(event.get("symbol") or "XAU").upper()
  pip = _number(event.get("pip_size")) or pip_for(symbol)
  stream = str(event.get("stream") or "").strip() or "algo_auto"
  return {
    "position_id": int(position_id),
    "group_id": group_id,
    "trade_stream": stream if stream in {"algo_auto", "algo_manual"} else "algo_auto",
    "symbol": symbol,
    "direction": (str(event.get("direction") or "").upper() or None),
    "deal_ids": str(event.get("deal_ids") or ""),
    "entry_price": _number(event.get("leg_entry_price")),
    "exit_price": exit_price,
    "volume": int(volume),
    "stop_price": _number(event.get("stop_loss")),
    "pip_size": pip,
    "gross_usd": _number(event.get("gross_usd")),
    "commission_usd": _number(event.get("commission_usd")),
    "swap_usd": _number(event.get("swap_usd")),
    "net_usd": _number(event.get("net_usd")),
    "balance_after_usd": _number(event.get("balance_after_usd")),
    "booked_exit_price": _number(event.get("booked_exit_price")),
    "slippage_pips": _number(event.get("slippage_pips")),
    "stop_slippage_pips": _number(event.get("stop_slippage_pips")),
    "closed_at": int(_number(event.get("deal_timestamp")) or _number(event.get("timestamp")) or time.time()),
    "settled_at": int(time.time()),
  }


def aggregate(rows: list[dict], *, fallback_stop_pips: float | None = None) -> dict:
  """The group figures from its position settlements: volume-weighted exit and pips, summed money, R over the volume-weighted initial risk."""
  volume = sum(row["volume"] for row in rows)

  def total(key: str) -> float | None:
    values = [row[key] for row in rows]
    return None if any(value is None for value in values) else round(sum(values), 4)

  def weighted(values: list[tuple[float, int]]) -> float | None:
    weight = sum(vol for _, vol in values)
    return None if not values or weight <= 0 else sum(value * vol for value, vol in values) / weight

  pips, risks = [], []
  for row in rows:
    if row["entry_price"] is None or row["direction"] not in {"BUY", "SELL"}:
      continue
    sign = 1.0 if row["direction"] == "BUY" else -1.0
    pips.append(((row["exit_price"] - row["entry_price"]) * sign / row["pip_size"], row["volume"]))
    if row["stop_price"]:
      risks.append((abs(row["entry_price"] - row["stop_price"]) / row["pip_size"], row["volume"]))
  realized = weighted(pips) if len(pips) == len(rows) else None
  risk = weighted(risks) if len(risks) == len(rows) else fallback_stop_pips
  last = max(rows, key=lambda row: (row["closed_at"], row["position_id"]))
  return {
    "real_exit_price": round(sum(row["exit_price"] * row["volume"] for row in rows) / volume, 6),
    "gross_usd": total("gross_usd"),
    "commission_usd": total("commission_usd"),
    "swap_usd": total("swap_usd"),
    "net_usd": total("net_usd"),
    "balance_after_usd": last["balance_after_usd"],
    "stop_slippage_pips": weighted([(row["stop_slippage_pips"], row["volume"]) for row in rows if row["stop_slippage_pips"] is not None]),
    "realized_pips": None if realized is None else round(realized, 4),
    "weighted_risk_pips": None if risk is None or risk <= 0 else round(risk, 4),
    "net_r": None if realized is None or risk is None or risk <= 0 else round(realized / risk, 6),
    "closed_at": last["closed_at"],
    "symbol": last["symbol"],
    "direction": last["direction"],
    "trade_stream": last["trade_stream"],
  }


async def record_position_settlement(connect, event: dict) -> str | None:
  """Store one settlement and, when the group is complete, update (or create) its result row. Returns the group id when the group was written."""
  row = parse_settlement(event)
  if row is None:
    log.warning("position_close_settled unusable position=%s", event.get("position_id"))
    return None
  columns = list(row)
  async with connect() as db:
    previous = await db.fetchval("SELECT 1 FROM auto_trade_position_settlements WHERE position_id = $1", row["position_id"])
    await db.execute(
      f"INSERT INTO auto_trade_position_settlements ({', '.join(columns)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(columns)))}) "
      f"ON CONFLICT (position_id) DO UPDATE SET {', '.join(f'{name} = excluded.{name}' for name in columns if name != 'position_id')}",
      *[row[name] for name in columns],
    )
    group_id = row["group_id"]
    if group_id.startswith("unattributed:"):
      return None
    settled = [dict(item) for item in await db.fetch("SELECT * FROM auto_trade_position_settlements WHERE group_id = $1", group_id)]
    have = {int(item["position_id"]) for item in settled}
    expected = {int(value) for value in (event.get("group_position_ids") or [])}
    expected |= {int(item["position_id"]) for item in await db.fetch("SELECT position_id FROM auto_trade_fills WHERE group_id = $1", group_id)}
    if expected - have:
      return None
    result = await db.fetchrow("SELECT weighted_risk_pips, stop_pips, correction_source FROM auto_trade_results WHERE group_id = $1", group_id)
    fill = await db.fetchrow("SELECT trade_key, stop_pips, setup_type FROM auto_trade_fills WHERE group_id = $1 ORDER BY filled_at ASC LIMIT 1", group_id)
    fallback = None
    for source in (result, fill):
      if source is not None and fallback is None:
        fallback = _number(source["stop_pips"])
    group = aggregate(settled, fallback_stop_pips=fallback)
    now = int(time.time())
    if result is None:
      # A plan the books never knew closed (10 Dec 2026: resting orders that filled and stopped inside one poll): the broker's money makes the row.
      pips = group["realized_pips"]
      if pips is None:
        return None
      await db.execute(
        "INSERT INTO auto_trade_results (group_id, trade_key, trade_stream, result_pips, closed_at, setup_type, direction, symbol, stop_pips) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) ON CONFLICT (group_id) DO NOTHING",
        group_id, fill["trade_key"] if fill else f"algo:{group_id}", group["trade_stream"], round(pips, 1), group["closed_at"],
        fill["setup_type"] if fill else None, group["direction"], group["symbol"], fallback,
      )
    await db.execute(
      "UPDATE auto_trade_results SET exit_source = $2, real_exit_price = $3, gross_usd = $4, commission_usd = $5, swap_usd = $6, net_usd = $7, "
      "balance_after_usd = $8, stop_slippage_pips = $9, settled_at = $10 WHERE group_id = $1",
      group_id, BROKER_DEAL, group["real_exit_price"], group["gross_usd"], group["commission_usd"], group["swap_usd"], group["net_usd"],
      group["balance_after_usd"], group["stop_slippage_pips"], now,
    )
    if group["net_r"] is not None:
      # An audited historical correction keeps its figures; only an uncorrected (or previously settled) row takes the recomputed pips and R.
      await db.execute(
        "UPDATE auto_trade_results SET realized_pips = $2, weighted_risk_pips = $3, net_r = $4, result_method = 'fills_v1', correction_source = $5, "
        "corrected_at = $6 WHERE group_id = $1 AND (correction_source IS NULL OR correction_source = $5)",
        group_id, group["realized_pips"], group["weighted_risk_pips"], group["net_r"], CORRECTION_SOURCE, now,
      )
  if previous is None and row["stop_slippage_pips"] is not None:
    await _count_slippage(row["symbol"], row["stop_slippage_pips"])
  return row["group_id"]


async def _count_slippage(symbol: str, pips: float) -> None:
  try:
    from app.persistence import redis_state

    key = f"auto_trade:metrics:{symbol}"
    client = redis_state.get_client()
    await client.hincrbyfloat(key, "stop_slippage_pips_sum", pips)
    await client.hincrby(key, "stop_slippage_count", 1)
  except Exception:
    log.exception("stop slippage metric failed symbol=%s", symbol)
