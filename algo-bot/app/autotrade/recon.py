"""ACC1: every trading day the books must reconcile to the broker balance.

At the 21:00 UTC roll (and on ``/recon``) the change of the account balance, read from the snapshot the executor already publishes, is set against the sum
of the settled positions' net money (all streams). A gap above ``recon.alert_usd``, or a group still estimated a day after it closed, is sent to the
owner. Deposits and withdrawals are not visible to the snapshot: the owner accounts for them by hand.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

log = logging.getLogger(__name__)

ROLL_HOUR_UTC = 21
ROLL_GRACE_SECONDS = 60
UNSETTLED_AFTER_SECONDS = 86400
# A snapshot older than this says nothing about the balance at the roll.
SNAPSHOT_MAX_AGE_SECONDS = 600
DAY = 86400


@dataclass(frozen=True)
class ReconSettings:
  alert_usd: float = 20.0


class ReconConfigError(ValueError):
  pass


def parse_recon(section: Any) -> ReconSettings:
  if section is None:
    return ReconSettings()
  if hasattr(section, "to_dict"):
    section = section.to_dict()
  elif not isinstance(section, dict):
    section = {key: getattr(section, key) for key in ("alert_usd",) if hasattr(section, key)}
  unknown = sorted(set(section) - {"alert_usd"})
  if unknown:
    raise ReconConfigError(f"recon has unknown keys {unknown}")
  value = section.get("alert_usd", 20.0)
  if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
    raise ReconConfigError(f"recon.alert_usd must be a number above 0, got {value!r}")
  return ReconSettings(alert_usd=float(value))


def _config():
  # imported late: config loading validates this module's own section
  from app.core.config import runtime_config

  return runtime_config


def settings() -> ReconSettings:
  return parse_recon(getattr(_config(), "recon", None))


def last_roll(now: float) -> int:
  """The latest 21:00 UTC at or before ``now``."""
  roll = (int(now) // DAY) * DAY + ROLL_HOUR_UTC * 3600
  return roll if roll <= now else roll - DAY


def day_label(roll: int) -> str:
  return datetime.fromtimestamp(roll, tz=timezone.utc).strftime("%Y-%m-%d")


async def read_balance(client, *, now: float, symbols: tuple[str, ...]) -> float | None:
  for symbol in symbols:
    raw = await client.get(f"auto_trade:executor_snapshot:{symbol}")
    if raw is None:
      continue
    try:
      snapshot = json.loads(raw)
      balance = float(snapshot.get("account_balance"))
      taken = float(snapshot.get("timestamp") or snapshot.get("updated_at") or snapshot.get("snapshot_timestamp") or now)
    except (TypeError, ValueError, AttributeError, json.JSONDecodeError):
      continue
    if balance > 0 and now - taken <= SNAPSHOT_MAX_AGE_SECONDS:
      return balance
  return None


async def measure(connect, *, start: int, end: int, balance_open: float | None, balance_close: float | None, now: float) -> dict:
  """The reconciliation of the window ``(start, end]`` from the settlements and result rows."""
  async with connect() as db:
    recorded = await db.fetchval(
      "SELECT COALESCE(SUM(net_usd), 0) FROM auto_trade_position_settlements WHERE closed_at > $1 AND closed_at <= $2", start, end,
    )
    estimated = await db.fetchval(
      "SELECT count(*) FROM auto_trade_results WHERE closed_at > $1 AND closed_at <= $2 AND exit_source IS DISTINCT FROM 'broker_deal'", start, end,
    )
    unsettled = [dict(row) for row in await db.fetch(
      "SELECT group_id, setup_type, symbol, realized_pips, result_pips, exit_source FROM auto_trade_results "
      "WHERE closed_at > $1 AND closed_at <= $2 AND exit_source IS DISTINCT FROM 'broker_deal' ORDER BY closed_at",
      int(now) - 3 * DAY, int(now) - UNSETTLED_AFTER_SECONDS,
    )]
    unattributed = await db.fetchval(
      "SELECT count(*) FROM auto_trade_position_settlements WHERE closed_at > $1 AND closed_at <= $2 AND group_id LIKE 'unattributed:%'", start, end,
    )
  broker_delta = None if balance_open is None or balance_close is None else round(balance_close - balance_open, 2)
  recorded_delta = round(float(recorded or 0), 2)
  return {
    "balance_open": balance_open,
    "balance_close": balance_close,
    "broker_delta": broker_delta,
    "recorded_delta": recorded_delta,
    "gap": None if broker_delta is None else round(broker_delta - recorded_delta, 2),
    "rows_estimated": int(estimated or 0),
    "rows_unsettled": len(unsettled),
    "unsettled": unsettled,
    "unattributed": int(unattributed or 0),
  }


def needs_alert(result: dict, config: ReconSettings) -> bool:
  gap = result.get("gap")
  return (gap is not None and abs(gap) > config.alert_usd) or result.get("rows_unsettled", 0) > 0


def _money(value: float | None, *, signed: bool = False) -> str:
  if value is None:
    return "n/a"
  sign = "−" if value < 0 else ("+" if signed else "")
  return f"{sign}${abs(value):,.2f}"


def result_phrase(pips: Any) -> str:
  if pips is None:
    return "Result: not measured"
  value = float(pips)
  return f"Result: {abs(value):g} pips {'loss' if value < 0 else 'win'}"


def card(day: str, result: dict, config: ReconSettings) -> str:
  alert = needs_alert(result, config)
  lines = [
    f"📒 <b>Reconciliation {day}</b>{' ⚠️' if alert else ''}",
    f"Balance {_money(result['balance_open'])} → {_money(result['balance_close'])} ({_money(result['broker_delta'], signed=True)})",
    f"Recorded from broker deals {_money(result['recorded_delta'], signed=True)}",
    f"Gap {_money(result['gap'], signed=True)} (alert above {_money(config.alert_usd)})",
  ]
  if result["gap"] is not None and abs(result["gap"]) > config.alert_usd:
    lines.append("Deposits or withdrawals are not visible here; check them by hand.")
  if result["unattributed"]:
    lines.append(f"Closed positions with no known plan: {result['unattributed']}")
  lines.append(f"Estimated rows in the day: {result['rows_estimated']}")
  lines.extend(result.get("gate_lines") or ())
  if result["unsettled"]:
    lines.append(f"Still estimated after 24h: {result['rows_unsettled']}")
    for row in result["unsettled"][:10]:
      pips = row.get("realized_pips") if row.get("realized_pips") is not None else row.get("result_pips")
      lines.append(f"• {html.escape(str(row['group_id'])[:24])} {html.escape(str(row.get('setup_type') or ''))} · {result_phrase(pips)}")
  return "\n".join(lines)


def _symbols() -> tuple[str, ...]:
  from app.runtime.instruments import enabled_instruments

  return tuple(enabled_instruments(_config())) or ("XAU",)


async def run_daily(client, *, now: float | None = None, send=None) -> dict:
  """Record the trading day that just rolled; send the card only when something needs the owner."""
  from app.persistence import store

  now = time.time() if now is None else now
  end = last_roll(now)
  start, day = end - DAY, day_label(end)
  config = settings()
  balance_close = await read_balance(client, now=now, symbols=_symbols())
  async with store._connect() as db:
    previous = await db.fetchrow("SELECT balance_close FROM daily_balance_recon WHERE day < $1 AND balance_close IS NOT NULL ORDER BY day DESC LIMIT 1", day)
  balance_open = None if previous is None else float(previous["balance_close"])
  result = await measure(store._connect, start=start, end=end, balance_open=balance_open, balance_close=balance_close, now=now)
  async with store._connect() as db:
    await db.execute(
      "INSERT INTO daily_balance_recon (day, roll_at, balance_open, balance_close, broker_delta, recorded_delta, gap, rows_estimated, rows_unsettled, created_at) "
      "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) ON CONFLICT (day) DO UPDATE SET balance_open = excluded.balance_open, "
      "balance_close = excluded.balance_close, broker_delta = excluded.broker_delta, recorded_delta = excluded.recorded_delta, gap = excluded.gap, "
      "rows_estimated = excluded.rows_estimated, rows_unsettled = excluded.rows_unsettled, created_at = excluded.created_at",
      day, end, result["balance_open"], result["balance_close"], result["broker_delta"], result["recorded_delta"], result["gap"],
      result["rows_estimated"], result["rows_unsettled"], int(now),
    )
  result["gate_lines"] = await _gate_lines(client, now)
  if needs_alert(result, config):
    await client.hincrby("auto_trade:metrics:XAU", "recon_gap_alert", 1)
    await (send or _send_owner)(card(day, result, config))
  log.info("recon day=%s broker_delta=%s recorded_delta=%s gap=%s unsettled=%s", day, result["broker_delta"], result["recorded_delta"], result["gap"], result["rows_unsettled"])
  return result


async def on_demand(client, *, now: float | None = None) -> str:
  """``/recon``: the last trading day that was recorded, or today so far when nothing was."""
  from app.persistence import store

  now = time.time() if now is None else now
  config = settings()
  end = last_roll(now)
  async with store._connect() as db:
    row = await db.fetchrow("SELECT * FROM daily_balance_recon WHERE day = $1", day_label(end))
  if row is not None:
    result = await measure(
      store._connect, start=end - DAY, end=end, balance_open=_float(row["balance_open"]), balance_close=_float(row["balance_close"]), now=now,
    )
    result["gate_lines"] = await _gate_lines(client, now)
    return card(day_label(end), result, config)
  balance_now = await read_balance(client, now=now, symbols=_symbols())
  async with store._connect() as db:
    previous = await db.fetchrow("SELECT balance_close FROM daily_balance_recon WHERE balance_close IS NOT NULL ORDER BY day DESC LIMIT 1")
  opened = None if previous is None else float(previous["balance_close"])
  result = await measure(store._connect, start=end, end=int(now), balance_open=opened, balance_close=balance_now, now=now)
  result["gate_lines"] = await _gate_lines(client, now)
  return card(f"since {day_label(end)} {ROLL_HOUR_UTC}:00 UTC", result, config)


async def _gate_lines(client, now: float) -> list[str]:
  """GATE1: the tier table, the day's realized R and the brake state ride on this card; a failure here never hides the reconciliation."""
  try:
    from app.autotrade import live_gate

    return await live_gate.recon_lines(client, now=now)
  except Exception:
    log.exception("recon: risk tier lines unavailable")
    return []


def _float(value: Any) -> float | None:
  return None if value is None else float(value)


async def _send_owner(text: str) -> None:
  from app.bot.client import send_with_retry

  owner = _config().telegram.telegram_owner_id
  if owner:
    await send_with_retry(text, chat_id=owner)


async def recon_loop() -> None:
  from app.persistence import redis_state

  client = redis_state.get_client()
  while True:
    now = time.time()
    due = last_roll(now) + DAY + ROLL_GRACE_SECONDS
    await asyncio.sleep(max(1.0, due - now))
    try:
      await run_daily(client)
    except asyncio.CancelledError:
      raise
    except Exception:
      log.exception("daily reconciliation failed")
