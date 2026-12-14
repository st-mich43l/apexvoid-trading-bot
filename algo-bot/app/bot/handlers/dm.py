"""Owner DM command handlers and chart-photo handling."""

import asyncio
import logging
import re
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message

from app.signals.chart_analysis import analyse_chart_image
from app.autotrade.delivery import auto_trade_status_text, set_auto_trade_paused
from app.autotrade.funnel_diagnostics import auto_trade_funnel_text
from app.autotrade.strategy_funnel import (
  MAX_DAYS as STRATEGY_FUNNEL_MAX_DAYS,
  fetch_strategy_funnel,
  format_strategy_funnel,
  parse_args as parse_strategy_funnel_args,
  period_window as strategy_funnel_window,
)
from app.autotrade.setups_report import current_market_setups_text
from app.signals.manual_execution import (
  list_open_algo_auto_positions,
  request_close_all,
  request_close_auto_position,
)
from app.core.config import runtime_config
from app.runtime.instruments import for_instrument, live_instruments
from app.persistence import redis_state
from app.persistence.store import (
  get_all_signals,
  get_manual_signal,
  get_open_signals,
  get_pips_records,
  get_pips_summary,
  get_signal_cluster,
  get_untagged_signals,
)
from app.signals.broadcast import render_entry
from app.signals.parsing import (
  _NOTE_RE,
  _REOPEN_RE,
  _SL_RE,
  _TAG_RE,
  _TP_RE,
  _command_args,
  _is_owner,
  _num,
  _parse_close,
  _parse_modify_body,
  _period_range,
  _resolve_any_sid,
  _resolve_sid,
  _seq_token,
  _stats_range,
  _take_symbol,
)
from app.signals.reports import (
  build_stats,
  build_stats_by_symbol,
  format_review,
  format_stats,
)
from app.core.symbols import channel_for_symbol, resolve_command_symbol
from app.bot.client import bot, send_with_retry
from app.signals.trade_ops import (
  do_active,
  do_cancel,
  do_close,
  do_delete,
  do_modify,
  do_note,
  do_reopen,
  do_sl,
  do_tag,
  do_tp,
  do_uncclose,
  post_result,
  render_result,
)

log = logging.getLogger(__name__)
router = Router(name="dm")

_HELP_TEXT = """<b>Trade controls</b>

FX and XAU share one VIP channel — reply on the signal card, or pass
<code>SYMBOL</code> in DM (<code>/trade_close USDJPY #2 …</code>).
Daily <code>#N</code> is per symbol.

<b>Channel replies</b>
<code>active [#id]</code>
<code>close #id ±pips [%] | be</code>
<code>sl #id be|price</code>
<code>cancel #id</code>
<code>modify #id entry … sl … tp …</code>
<code>reopen #id [lo-hi]</code>
<code>tag #id &lt;setup&gt; [***]</code>
<code>note #id &lt;text&gt;</code>

<b>Owner DM commands</b>
<code>/trade [SYMBOL] BUY|SELL entry … [/ sl …] [/ tp …] [/ algo]</code>
<code>/trade_open [SYMBOL]</code>
<code>/trade_active [SYMBOL] [#id]</code>
<code>/trade_close [SYMBOL] #id ±pips [%] | be</code>
<code>/trade_close_auto [position_id]</code> — close one algo_auto position
<code>/trade_uncclose [SYMBOL] #id</code>
<code>/trade_tp [SYMBOL] #id TP +pips</code>
<code>/trade_sl [SYMBOL] #id be|price</code>
<code>/trade_cancel [SYMBOL] #id</code>
<code>/trade_delete [SYMBOL] #id</code>
<code>/trade_modify [SYMBOL] #id lo-hi | sl X | tp a/b/c</code>
<code>/trade_reopen [SYMBOL] #id [lo-hi]</code>
<code>/trade_tag [SYMBOL] #id|id:DB_ID &lt;setup&gt; [***]</code>
<code>/trade_untagged [N]</code>
<code>/trade_note [SYMBOL] #id &lt;text&gt;</code>
<code>/trade_review [SYMBOL] #id</code>
<code>/trade_map [SYMBOL]</code>
<code>/algo_status</code>
<code>/algo_setups [SYMBOL]</code> — current actionable setups vs structural memory
<code>/strategy_funnel [SYMBOL] [week|month|last week|last month|days]</code> — setups → trades → net R per strategy
<code>/scan_report [SYMBOL] [hours]</code>
<code>/algo_pause</code>
<code>/algo_resume</code>
<code>/algo_close_all confirm</code>
<code>/trade_stats [SYMBOL] [today|week|month]</code>
auto trade and algo manual are separate books
<code>/trade_pips [SYMBOL] [today|yesterday|week|last week]</code>"""


async def _bound_trade_symbol(
  sid: int,
  requested: str | None,
) -> str | None:
  """Resolve the signal's book; reject when a requested SYMBOL disagrees."""
  signal = await get_manual_signal(sid)
  if signal is None:
    return None
  actual = str(signal.get("symbol") or "XAU").upper()
  if requested is not None and requested != actual:
    return None
  return actual


def _missing_signal_hint(requested: str | None) -> str:
  if requested is None:
    return (
      "⚠️ Signal not found or ambiguous across symbols; "
      "specify <code>SYMBOL</code> (e.g. <code>USDJPY #2</code>)."
    )
  return "⚠️ Signal not found."

_WELCOME_TEXT = """👋 <b>Welcome to Apex Void Trading</b>

📢 <b>Public channel</b>
<a href="https://t.me/apexvoidtrading">@apexvoidtrading</a>

📚 <b>Trading Knowledge Base</b>
<a href="https://trading.apexvoid.net">trading.apexvoid.net</a>

✨ Follow the channel for public updates, and use the KB to study the Apex Void trading framework."""

# Per-user photo buffer — batches all photos sent within PHOTO_WINDOW seconds.
# Works regardless of media_group_id (handles sequential sends too).
# {user_id: {"photos": [...], "first_msg": msg, "thinking": msg|None, "task": task}}
_photo_buffer: dict[int, dict] = {}
PHOTO_WINDOW = 2.0


def _format_manual_signal(
  sig: dict,
  daily_seq: int,
  symbol: str = "XAU",
) -> str:
  return render_entry(
    {
      **sig,
      "daily_seq": daily_seq,
      "symbol": symbol,
    },
    "vip",
  )


async def _reopen_signal(
  source_id: int,
  entry_a: float | None,
  entry_b: float | None,
) -> tuple[dict, str] | None:
  source = await get_manual_signal(source_id)
  if source is None:
    return None
  symbol = source.get("symbol", "XAU")
  result = await do_reopen({
    "sid": source_id,
    "symbol": symbol,
    "entry_override": (
      (entry_a, entry_b) if entry_a is not None else None
    ),
  })
  if not result.get("ok"):
    return None
  text = await post_result(result, symbol)
  return result["record"], text


async def _move_stop(
  sid: int,
  target: str,
) -> tuple[dict, str] | None:
  signal = await get_manual_signal(sid)
  if signal is None:
    return None
  symbol = signal.get("symbol", "XAU")
  result = await do_sl({
    "sid": sid,
    "symbol": symbol,
    "sl": target,
  })
  if not result.get("ok"):
    return None
  return result["row"], render_result(result, symbol)


@router.message(Command("start"), F.chat.type == "private")
async def handle_start(msg: Message) -> None:
  await msg.answer(_WELCOME_TEXT)


@router.message(Command("algo_status", "auto_status"), F.chat.type == "private")
async def handle_auto_status(msg: Message) -> None:
  if not _is_owner(msg):
    return
  try:
    text = await auto_trade_status_text()
  except Exception:
    log.exception("algo_status failed")
    await msg.answer(
      "⚠️ <b>Algo bot status unavailable</b>\n"
      "Status build failed — check bot logs / Redis connectivity."
    )
    return
  # Telegram hard limit is 4096; clip before send so status never goes silent.
  if len(text) > 4000:
    text = text[:3990] + "\n… (truncated)"
  try:
    await msg.answer(text)
  except Exception:
    log.exception("algo_status send failed")
    await msg.answer(
      "⚠️ <b>Algo bot status send failed</b>\n"
      "Telegram rejected the status card. Try again shortly."
    )


@router.message(Command("algo_funnel", "algo funnel"), F.chat.type == "private")
async def handle_algo_funnel(msg: Message) -> None:
  if not _is_owner(msg):
    return
  raw = _command_args(msg).strip()
  symbol = raw.split()[0].upper() if raw else (
    runtime_config.analysis.scanner.symbols.split(",")[0].strip().upper()
  )
  try:
    text = await auto_trade_funnel_text(symbol)
  except Exception:
    log.exception("algo_funnel failed symbol=%s", symbol)
    await msg.answer(
      "⚠️ <b>Algo funnel unavailable</b>\n"
      "Could not read Redis metrics — check bot logs."
    )
    return
  if len(text) > 4000:
    text = text[:3990] + "\n… (truncated)"
  await msg.answer(text)


@router.message(Command("strategy_funnel"), F.chat.type == "private")
async def handle_strategy_funnel(msg: Message) -> None:
  if not _is_owner(msg):
    return
  usage = (
    "Usage: <code>/strategy_funnel [SYMBOL] [week|month|last week|last month|days]</code>\n"
    f"Default this week. Days 1-{STRATEGY_FUNNEL_MAX_DAYS}. Example: <code>/strategy_funnel XAU last month</code>"
  )
  parsed = parse_strategy_funnel_args(_command_args(msg))
  if parsed is None:
    await msg.answer(usage)
    return
  period, remainder = parsed
  symbol, rest = _take_symbol(remainder, default=None)
  if rest.strip():
    await msg.answer(usage)
    return
  now = datetime.now(ZoneInfo(runtime_config.telegram.presentation.seq_reset_tz))
  window = strategy_funnel_window(period, now)
  try:
    rows = await fetch_strategy_funnel(window.start, window.end, symbol)
    previous = None
    if window.previous is not None:
      previous = await fetch_strategy_funnel(window.previous.start, window.previous.end, symbol)
  except Exception:
    log.exception("strategy_funnel failed symbol=%s period=%s", symbol, period)
    await msg.answer(
      "⚠️ <b>Strategy funnel unavailable</b>\n"
      "Could not read the database — check bot logs."
    )
    return
  await msg.answer(format_strategy_funnel(rows, window, symbol, previous))


@router.message(Command("algo_setups", "setups"), F.chat.type == "private")
async def handle_algo_setups(msg: Message) -> None:
  if not _is_owner(msg):
    return
  raw = _command_args(msg).strip()
  symbol = raw.split()[0].upper() if raw else (
    runtime_config.analysis.scanner.symbols.split(",")[0].strip().upper()
  )
  try:
    text = await current_market_setups_text(symbol)
  except Exception:
    log.exception("algo_setups failed symbol=%s", symbol)
    await msg.answer(
      "⚠️ <b>Setups unavailable</b>\n"
      "Could not build the current market snapshot — check bot logs."
    )
    return
  if len(text) > 4000:
    text = text[:3990] + "\n… (truncated)"
  await msg.answer(text)


@router.message(Command("scan_report"), F.chat.type == "private")
async def handle_scan_report(msg: Message) -> None:
  if not _is_owner(msg):
    return
  raw = _command_args(msg)
  symbol, rest = _take_symbol(raw, default=None)
  symbol = (
    symbol or runtime_config.analysis.scanner.symbols.split(",")[0]
  ).strip().upper()
  hours = 24.0
  if rest.strip():
    try:
      hours = max(1.0, float(rest.strip().split()[0]))
    except ValueError:
      pass
  tf = runtime_config.analysis.scanner.execution_timeframe.upper()
  client = redis_state.get_client()
  # Owner-only compatibility command.  The automatic path consumes Go
  # opportunities and never imports the Python detector graph.
  from app.analysis_client.repository import PostgresAnalysisOpportunityRepository

  repository = PostgresAnalysisOpportunityRepository()
  import time

  rows = await repository.recent_for_symbol(
    symbol, timeframe=tf, since=int(time.time() - hours * 3600),
  )
  await msg.answer(
    f"📡 <b>Go analysis report {symbol} {tf}</b>\n"
    f"Lifecycle records in the last {hours:g}h: {len(rows)}"
  )


@router.message(Command("recon"), F.chat.type == "private")
async def handle_recon(msg: Message) -> None:
  if not _is_owner(msg):
    return
  from app.autotrade import recon

  await msg.answer(await recon.on_demand(redis_state.get_client()))


@router.message(Command("algo_pause", "auto_pause"), F.chat.type == "private")
async def handle_auto_pause(msg: Message) -> None:
  if not _is_owner(msg):
    return
  await set_auto_trade_paused(True)
  await msg.answer("⏸ <b>Algo bot paused</b>\nNo new entries will be opened.")


@router.message(Command("algo_resume", "auto_resume"), F.chat.type == "private")
async def handle_auto_resume(msg: Message) -> None:
  if not _is_owner(msg):
    return
  await set_auto_trade_paused(False)
  await msg.answer("▶️ <b>Algo bot resumed</b>\nNew qualified entries are enabled.")


@router.message(Command("algo_close_all", "auto_close_all"), F.chat.type == "private")
async def handle_auto_close_all(msg: Message) -> None:
  if not _is_owner(msg):
    return
  args = _command_args(msg).strip().lower()
  if args and args != "confirm":
    await msg.answer(
      "Usage: <code>/algo_close_all</code> then "
      "<code>/algo_close_all confirm</code>"
    )
    return
  if args != "confirm":
    try:
      status = await auto_trade_status_text()
      if len(status) > 2500:
        status = status[:2490] + "\n… (truncated)"
    except Exception:
      log.exception("algo_close_all status preview failed")
      status = "<i>status preview unavailable</i>"
    await msg.answer(
      "⚠️ <b>Flatten Algo bot?</b>\n"
      "This market-closes every open algo position and cancels pending "
      "limits.\n\n"
      "Send <code>/algo_close_all confirm</code> to proceed.\n\n"
      f"{status}"
    )
    return
  await set_auto_trade_paused(True)
  await request_close_all()
  await msg.answer(
    "🧹 <b>Flatten requested</b>\n"
    "New entries paused. Closing open positions at market — "
    "each position gets its own POSITION CLOSED card from the "
    "broker fill."
  )


@router.message(Command("trade_pips"), F.chat.type == "private")
async def handle_trade_pips(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw_period = _take_symbol(_command_args(msg), default=None)
  period = (raw_period or "today").lower()
  if period not in {"today", "yesterday", "week", "this week", "last week"}:
    await msg.answer(
      "Usage: <code>/trade_pips [SYMBOL] "
      "[today|yesterday|week|last week]</code>"
    )
    return
  start_ts, end_ts = _period_range(period)
  await msg.answer("📊 Calculating pips…")
  try:
    s = await get_pips_summary(start_ts, end_ts, symbol)
  except RuntimeError as e:
    await msg.answer(f"⚠️ {e}")
    return

  scope = symbol or "All symbols"
  if s['total'] == 0:
    await msg.answer(
      f"📊 No {escape(scope)} pips results found for <b>{period}</b>."
    )
    return

  net_icon = '💰' if s['net'] >= 0 else '🔻'
  net_sign = '+' if s['net'] >= 0 else ''
  label = f"{scope} · {period.title()}"
  lines = [
    f"📊 <b>Trade Pips — {escape(label)}</b>",
    "",
    f"✅ Wins:    {s['wins']} trade{'s' if s['wins'] != 1 else ''}  <b>+{s['win_pips']} pips</b>",
    f"❌ Losses:  {s['losses']} trade{'s' if s['losses'] != 1 else ''}  <b>-{s['loss_pips']} pips</b>",
    "──────────────",
    f"{net_icon} Net:    <b>{net_sign}{s['net']} pips</b>",
  ]
  await msg.answer("\n".join(lines))


@router.message(Command("trade_map"), F.chat.type == "private")
async def handle_trade_map(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, remainder = _take_symbol(_command_args(msg), default="XAU")
  if symbol is None or remainder:
    await msg.answer("Usage: <code>/trade_map [SYMBOL]</code>")
    return
  from app.autotrade.go_market_map_delivery import send_current_market_map

  if not await send_current_market_map(symbol):
    await msg.answer("⚠️ Market Map unavailable: waiting for complete feed windows.")
    return
  await msg.answer("✅ Market Map sent via the dedicated signal bot.")


@router.message(Command("help"), F.chat.type == "private")
async def handle_help(msg: Message) -> None:
  if not _is_owner(msg):
    return
  await msg.answer(_HELP_TEXT)


def _trade_symbol_catalog(selected: str | None = None) -> str:
  """Render the configured manual-trade surface from the runtime registry."""
  live = tuple(live_instruments(runtime_config))
  if selected is not None:
    live = tuple(item for item in live if item == selected)
  if not live:
    return "⛔ No live manual-trade symbol matches this request."
  lines = ["🧭 <b>ApexVoid trade symbols</b>"]
  for instrument_id in live:
    effective = for_instrument(runtime_config, instrument_id)
    identity = effective.identity
    manual = getattr(effective, "manual", None)
    if manual is not None and not bool(getattr(manual, "enabled", True)):
      continue
    entry_mode = getattr(manual, "entry_mode", None)
    entry_mode = getattr(entry_mode, "value", entry_mode)
    if not entry_mode:
      entry_mode = (
        "single"
        if str(getattr(effective.targeting.mode, "value", "")) == "fixed_rr"
        else "zone_ladder"
      )
    algo_enabled = bool(getattr(manual, "algo_enabled", True))
    algo = "algo ready" if algo_enabled else "notify only"
    broker = escape(identity.broker_symbol)
    timeframes = "/".join(identity.timeframes)
    lines.append(
      f"• <b>{escape(instrument_id)}</b> · {escape(str(entry_mode))} · "
      f"{algo} · broker {broker} · {escape(timeframes)}"
    )
  if len(lines) == 1:
    return "⛔ No live symbol has manual trading enabled."
  lines.extend([
    "",
    "Send: <code>/trade XAU buy 4473-4470 / sl 4467 / tp 76/82 / algo</code>",
    "Or: <code>/trade EURUSD buy 1.15007 / algo</code>",
  ])
  return "\n".join(lines)


@router.message(Command("trade"), F.chat.type == "private")
async def handle_trade(msg: Message) -> None:
  """List configured symbols or submit a signal through the shared path."""
  if not _is_owner(msg):
    return
  raw = _command_args(msg).strip()
  if not raw:
    await msg.answer(_trade_symbol_catalog())
    return
  head, _, remainder = raw.partition(" ")
  symbol = resolve_command_symbol(head)
  if symbol is None:
    await msg.answer(
      "⚠️ Unknown symbol. Use <code>/trade</code> to list configured books."
    )
    return
  if symbol not in live_instruments(runtime_config):
    await msg.answer(
      f"⛔ {escape(symbol)} is configured but not live for manual execution."
    )
    return
  effective = for_instrument(runtime_config, symbol)
  manual = getattr(effective, "manual", None)
  if manual is not None and not bool(getattr(manual, "enabled", True)):
    await msg.answer(f"⛔ Manual trading is disabled for {escape(symbol)}.")
    return
  if not remainder.strip():
    await msg.answer(_trade_symbol_catalog(symbol))
    return
  action = remainder.split(maxsplit=1)[0].upper()
  if action not in {"BUY", "SELL"}:
    await msg.answer(
      "Usage: <code>/trade SYMBOL BUY|SELL entry-or-zone "
      "[/ sl PRICE] [/ tp PRICES] [/ algo]</code>"
    )
    return
  if (
    re.search(r"(?i)(?:^|\s)/\s*algo(?:\s|$)", remainder)
    and manual is not None
    and not bool(getattr(manual, "algo_enabled", True))
  ):
    await msg.answer(f"⛔ Algo execution is disabled for {escape(symbol)}.")
    return
  # Rewrite aliases (e.g. XAUUSD) to the canonical configured id before the
  # existing parser.  Submission, news guard, DB write, channel broadcast,
  # and algo arming remain one shared implementation with legacy free text.
  from app.bot.handlers.fallback import manual_signal_usage, submit_manual_signal

  if not await submit_manual_signal(msg, f"{symbol} {remainder.strip()}"):
    await msg.answer(manual_signal_usage())


@router.message(Command("trade_open"), F.chat.type == "private")
async def handle_trade_open(msg: Message) -> None:
  """List currently-open signals so stale ones can be spotted and closed."""
  if not _is_owner(msg):
    return
  symbol, _ = _take_symbol(_command_args(msg), default=None)
  opens = await get_open_signals(symbol)
  if not opens:
    await msg.answer("📭 No open signals.")
    return
  lines = ["📂 <b>Open signals</b>"]
  for sig in opens:
    seq = sig.get("daily_seq") or sig["id"]
    used = sum(float(leg["frac"]) for leg in (sig.get("legs") or []))
    remaining = round(max(0.0, 1.0 - used) * 100)
    entry_end = sig["entry_end"] if sig["entry_end"] is not None else sig["entry"]
    lines.append(
      f"#{seq} {escape(sig.get('symbol', 'XAU'))} {escape(sig['action'])} "
      f"{_num(sig['entry'])}–{_num(entry_end)} · SL {_num(sig['sl'])} · "
      f"{escape(sig['fill_state'])} · {remaining}% open"
    )
  await msg.answer("\n".join(lines))


@router.message(Command("trade_active"), F.chat.type == "private")
async def handle_trade_active(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  explicit_seq = _seq_token(raw) if raw else None
  sid = await _resolve_sid(explicit_seq, None, symbol)
  if sid is None:
    await msg.answer(
      _missing_signal_hint(symbol)
      if explicit_seq is not None
      else (
        "⚠️ Signal not found or ambiguous; specify "
        "<code>/trade_active [SYMBOL] #N</code>."
      )
    )
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_active({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
  })
  text = await post_result(result, symbol)
  await msg.answer(text)


@router.message(Command("trade_close"), F.chat.type == "private")
async def handle_trade_close(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  parsed = _parse_close(f"close {raw}")
  if parsed is None:
    await msg.answer(
      "Usage: <code>/trade_close [SYMBOL] #N +50 50%</code>, "
      "<code>#N -30</code>, or <code>#N be</code>"
    )
    return
  explicit_seq, pips, frac = parsed
  sid = await _resolve_sid(explicit_seq, None, symbol)
  if sid is None:
    await msg.answer(_missing_signal_hint(symbol))
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_close({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
    "pips": pips,
    "frac": "be" if raw.lower().endswith(" be") else frac,
  })
  # See handle_trade_cancel: a broker-deferred algo close isn't final yet -
  # _handle_manual_closed posts the one real channel update once C#
  # confirms it, so only acknowledge the owner in DM here.
  if result.get("pending"):
    await msg.answer(render_result(result, symbol, "vip"))
  else:
    await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_close_auto"), F.chat.type == "private")
async def handle_trade_close_auto(msg: Message) -> None:
  """Close ONE fully-autonomous (algo_auto) broker position immediately.

  Unlike /trade_close, there's no owner-typed signal id to resolve from -
  an algo_auto trade was never typed by the owner, so it has no
  manual_signals row/#seq. With no argument, list the open candidates
  (position_id, symbol, direction, entry) so the owner can pick one; with
  a position_id argument, close it now on the real broker and let the
  broker fill compute win/loss (the same POSITION CLOSED card /auto_close_all
  already produces per-position, via ApplyOwnerCloseAsync).
  """
  if not _is_owner(msg):
    return
  raw = _command_args(msg).strip()
  if raw:
    try:
      position_id = int(raw.split()[-1])
    except ValueError:
      await msg.answer(
        "Usage: <code>/trade_close_auto</code> to list open positions, "
        "or <code>/trade_close_auto POSITION_ID</code> to close one."
      )
      return
    open_positions = await list_open_algo_auto_positions()
    if not any(row["position_id"] == position_id for row in open_positions):
      await msg.answer(
        f"⚠️ No open algo_auto position with id {position_id}. "
        "Send <code>/trade_close_auto</code> to see current ones."
      )
      return
    await request_close_auto_position(position_id)
    await msg.answer(
      f"🧹 <b>Close requested</b> — algo_auto position {position_id} "
      "closing at market. The POSITION CLOSED card follows once the "
      "broker confirms the fill."
    )
    return
  open_positions = await list_open_algo_auto_positions()
  if not open_positions:
    await msg.answer("No open algo_auto (fully-autonomous) positions right now.")
    return
  lines = ["<b>Open algo_auto positions</b>"]
  for row in open_positions:
    lines.append(
      f"#{row['position_id']}  {escape(str(row['symbol']))} "
      f"{escape(str(row['direction'] or '?'))} @ {row['entry_price']}"
    )
  lines.append("")
  lines.append("Close one: <code>/trade_close_auto POSITION_ID</code>")
  await msg.answer("\n".join(lines))


@router.message(Command("trade_tp"), F.chat.type == "private")
async def handle_trade_tp(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  match = _TP_RE.match(f"tp {raw}")
  if not match:
    await msg.answer(
      "Usage: <code>/trade_tp [SYMBOL] #N TP_NUMBER +PIPS</code>"
    )
    return
  seq = int(match.group(1))
  sid = await _resolve_sid(seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Open signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_tp({
    "sid": sid,
    "symbol": symbol,
    "tp_number": int(match.group(2)),
    "pips": int(match.group(3)),
  })
  await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_uncclose", "trade_restore"), F.chat.type == "private")
async def handle_trade_uncclose(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  seq = _seq_token(raw)
  if seq is None:
    await msg.answer(
      "Usage: <code>/trade_uncclose [SYMBOL] #N</code>"
    )
    return
  sid = await _resolve_any_sid(seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_uncclose({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
  })
  await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_cancel"), F.chat.type == "private")
async def handle_trade_cancel(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  sid = await _resolve_sid(_seq_token(raw), None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_cancel({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
  })
  # A broker-deferred algo cancel is not final yet - manual_execution.py's
  # confirmation handler (_handle_manual_cancelled) posts the one real
  # channel update once C# actually confirms it. post_result here would
  # ALSO fan out to the channel for this still-pending state, duplicating
  # that later "cancelled" post - so only acknowledge the owner in DM.
  if result.get("pending"):
    await msg.answer(render_result(result, symbol, "vip"))
  else:
    await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_delete"), F.chat.type == "private")
async def handle_trade_delete(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  seq = _seq_token(raw)
  if seq is None:
    await msg.answer(
      "Usage: <code>/trade_delete [SYMBOL] #N</code>"
    )
    return
  sid = await _resolve_any_sid(seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_delete({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
  })
  # Pending algo delete waits for broker cancel confirm; the confirmation
  # handler hard-deletes and DMs 🗑 deleted. Ack only in DM here so we do
  # not pretend the channel card is already gone.
  if result.get("pending"):
    await msg.answer(render_result(result, symbol, "vip"))
  else:
    await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_modify"), F.chat.type == "private")
async def handle_trade_modify(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  seq = _seq_token(raw)
  _modify_usage = (
    "Usage: <code>/trade_modify [SYMBOL] #N lo-hi</code>\n"
    "Or: <code>#N sl X</code> · <code>#N tp a/b/c</code> · "
    "<code>#N entry lo-hi sl X tp a/b/c</code>"
  )
  if seq is None:
    await msg.answer(_modify_usage)
    return
  # Strip the leading #N so the remaining body is entry/sl/tp fragments.
  body = re.sub(r"^#?\d+\s*", "", raw.strip(), count=1)
  sid = await _resolve_sid(seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  signal = await get_manual_signal(sid)
  if signal is None:
    await msg.answer("⚠️ Signal not found.")
    return
  fields = _parse_modify_body(
    body,
    action=signal["action"],
    entry=float(signal["entry"]),
    entry_end=signal.get("entry_end"),
  )
  if fields is None:
    await msg.answer(_modify_usage)
    return
  result = await do_modify({
    "sid": sid,
    "symbol": symbol,
    "reply_to": None,
    **fields,
  })
  if result.get("pending"):
    await msg.answer(render_result(result, symbol, "vip"))
  else:
    await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_sl"), F.chat.type == "private")
async def handle_trade_sl(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  match = _SL_RE.match(f"sl {raw}")
  if not match:
    await msg.answer(
      "Usage: <code>/trade_sl [SYMBOL] #N be|price</code>"
    )
    return
  explicit_seq = int(match.group(1)) if match.group(1) else None
  sid = await _resolve_sid(explicit_seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_sl({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
    "sl": match.group(2),
  })
  # See handle_trade_cancel: a broker-deferred algo SL move isn't final yet
  # - _handle_manual_sl_moved posts the one real channel update once C#
  # confirms it, so only acknowledge the owner in DM here.
  if result.get("pending"):
    await msg.answer(render_result(result, symbol, "vip"))
  else:
    await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_reopen"), F.chat.type == "private")
async def handle_trade_reopen(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  match = _REOPEN_RE.match(f"reopen {raw}")
  if not match:
    await msg.answer(
      "Usage: <code>/trade_reopen [SYMBOL] #N [lo-hi]</code>"
    )
    return
  explicit_seq = int(match.group(1)) if match and match.group(1) else None
  source_id = await _resolve_any_sid(explicit_seq, None, symbol)
  if source_id is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(source_id, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  entry_a = float(match.group(2)) if match and match.group(2) else None
  entry_b = float(match.group(3)) if match and match.group(3) else None
  override = (entry_a, entry_b) if entry_a is not None else None
  result = await do_reopen({
    "sid": source_id,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
    "entry_override": override,
  })
  text = await post_result(result, symbol)
  await msg.answer(text)


@router.message(Command("trade_tag"), F.chat.type == "private")
async def handle_trade_tag(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  match = _TAG_RE.match(f"tag {raw}")
  if not match:
    await msg.answer(
      "Usage: <code>/trade_tag [SYMBOL] #N|id:DB_ID setup [***]</code>"
    )
    return
  seq_token = match.group(1)
  absolute_id = match.group(2)
  if absolute_id:
    signal = await get_manual_signal(int(absolute_id))
    if signal is None:
      await msg.answer("⚠️ Signal not found.")
      return
    if symbol is not None and signal.get("symbol", "XAU") != symbol:
      await msg.answer("⚠️ Signal not found.")
      return
    sid = signal["id"]
    seq = signal.get("daily_seq") or sid
  else:
    seq = int(seq_token)
    sid = await _resolve_any_sid(seq, None, symbol)
  if sid is None:
    await msg.answer(_missing_signal_hint(symbol))
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  setup_type = match.group(3).lower()
  grade = match.group(4)
  confluence = None
  if grade:
    confluence = len(grade) if grade.startswith("*") else int(grade)
  result = await do_tag({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
    "seq": seq,
    "setup": setup_type,
    "stars": confluence,
  })
  await msg.answer(await post_result(result, symbol))


def _untagged_outcome(signal: dict) -> str:
  result = signal.get("result_pips")
  if result is None:
    return escape(signal.get("status") or "open")
  result = int(result)
  return f"{result:+d}p" if result else "0p"


@router.message(Command("trade_untagged"), F.chat.type == "private")
async def handle_trade_untagged(msg: Message) -> None:
  if not _is_owner(msg):
    return
  raw = _command_args(msg)
  if raw:
    if not raw.isdigit() or not 1 <= int(raw) <= 100:
      await msg.answer("Usage: <code>/trade_untagged [1-100]</code>")
      return
    limit = int(raw)
  else:
    limit = 20
  signals = await get_untagged_signals(limit)
  if not signals:
    await msg.answer("✅ No untagged signals.")
    return
  tz = ZoneInfo(runtime_config.telegram.presentation.seq_reset_tz)
  lines = [f"📋 <b>Untagged signals ({len(signals)})</b>"]
  for signal in signals:
    signal_id = signal["id"]
    date = datetime.fromtimestamp(signal["ts"], tz).strftime("%d %b")
    entry_end = signal.get("entry_end")
    if entry_end is None:
      entry_end = signal["entry"]
    lines.append(
      f"· id:{signal_id} · {date} · {escape(signal['action'])} "
      f"{_num(signal['entry'])}–{_num(entry_end)} · "
      f"{_untagged_outcome(signal)} → "
      f"<code>/trade_tag id:{signal_id} &lt;setup&gt; **</code>"
    )
  await msg.answer("\n".join(lines))


@router.message(Command("trade_note"), F.chat.type == "private")
async def handle_trade_note(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  match = _NOTE_RE.match(f"note {raw}")
  if not match:
    await msg.answer(
      "Usage: <code>/trade_note [SYMBOL] #N text</code>"
    )
    return
  seq = int(match.group(1))
  sid = await _resolve_any_sid(seq, None, symbol)
  if sid is None:
    await msg.answer("⚠️ Signal not found.")
    return
  symbol = await _bound_trade_symbol(sid, symbol)
  if symbol is None:
    await msg.answer(_missing_signal_hint(None))
    return
  result = await do_note({
    "sid": sid,
    "symbol": symbol,
    "chat_id": channel_for_symbol(symbol),
    "reply_to": None,
    "seq": seq,
    "text": match.group(2).strip(),
  })
  await msg.answer(await post_result(result, symbol))


@router.message(Command("trade_review"), F.chat.type == "private")
async def handle_trade_review(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  seq = _seq_token(raw)
  sid = await _resolve_any_sid(seq, None, symbol)
  cluster = await get_signal_cluster(sid) if sid is not None else []
  if not cluster:
    await msg.answer("⚠️ Signal not found.")
    return
  await msg.answer(format_review(cluster))


@router.message(Command("trade_stats"), F.chat.type == "private")
async def handle_trade_stats(msg: Message) -> None:
  if not _is_owner(msg):
    return
  symbol, raw = _take_symbol(_command_args(msg), default=None)
  period = (raw or "today").lower()
  if period not in {"today", "week", "month", "all"}:
    await msg.answer(
      "Usage: <code>/trade_stats [SYMBOL] [today|week|month]</code>\n"
      "Auto trade and algo manual are separate books."
    )
    return
  start_ts, end_ts = _stats_range(period)
  records = await get_pips_records(start_ts, end_ts, symbol)
  signals = await get_all_signals(symbol)
  label = f"{symbol} {period}" if symbol else period
  sessions = runtime_config.analysis.sessions
  # asia_start/london_start/ny_start are fixed UTC session-open hours
  # (22/7/13) -- not seq_reset_tz, which is the viewer-local day boundary
  # and unrelated to global market session classification.
  stats = build_stats(
    records,
    signals,
    "UTC",
    sessions.asia_start,
    sessions.london_start,
    sessions.ny_start,
  )
  stats_by_symbol = None
  if symbol is None:
    stats_by_symbol = build_stats_by_symbol(
      records,
      signals,
      "UTC",
      sessions.asia_start,
      sessions.london_start,
      sessions.ny_start,
    )
  await msg.answer(
    format_stats(stats, label, stats_by_symbol=stats_by_symbol)
  )


async def _flush_photo_buffer(user_id: int) -> None:
  await asyncio.sleep(PHOTO_WINDOW)
  entry = _photo_buffer.pop(user_id, None)
  if not entry:
    return
  thinking = entry.get("thinking")
  first_msg = entry["first_msg"]
  if thinking is None:
    thinking = await first_msg.answer("🔍 Processing…")
  await _run_chart_analysis(entry["photos"], first_msg, thinking)


async def _run_chart_analysis(
  photos: list,
  first_msg: Message,
  thinking: Message,
) -> None:
  count = len(photos)
  try:
    await thinking.edit_text(f"🔍 Analysing {count} chart{'s' if count > 1 else ''}…")
    images = [await bot.download(p) for p in photos]
    analysis_html = await analyse_chart_image(images, media_type="image/jpeg")
  except Exception as e:
    log.error("Chart analysis error: %s", e)
    await thinking.edit_text(f"⚠️ Analysis failed: {e}")
    return

  await thinking.edit_text(f"📊 <b>Chart Analysis</b>\n\n{analysis_html}")
  try:
    await send_with_retry(f"📊 <b>Chart Analysis</b>\n\n{analysis_html}")
    await first_msg.answer("✅ Pushed to channel.")
  except Exception as e:
    log.warning("Could not push chart analysis to channel: %s", e)
    await first_msg.answer("⚠️ Could not push to channel.")


@router.message(F.chat.type == "private", F.photo)
async def handle_chart_photo(msg: Message) -> None:
  """Analyse chart screenshot(s) sent as DM photo(s), reply in DM and push."""
  if not _is_owner(msg):
    return

  user_id = msg.from_user.id
  photo = msg.photo[-1]

  is_leader = user_id not in _photo_buffer
  if is_leader:
    _photo_buffer[user_id] = {
      "photos": [], "first_msg": msg, "thinking": None, "task": None,
    }

  entry = _photo_buffer[user_id]
  entry["photos"].append(photo)

  old_task = entry.get("task")
  if old_task and not old_task.done():
    old_task.cancel()
  entry["task"] = asyncio.create_task(_flush_photo_buffer(user_id))

  if is_leader:
    thinking = await msg.answer("🔍 Collecting charts…")
    if user_id in _photo_buffer:
      _photo_buffer[user_id]["thinking"] = thinking
