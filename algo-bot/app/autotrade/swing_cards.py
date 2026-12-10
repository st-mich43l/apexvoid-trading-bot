"""PR-SW1: the Telegram side of the HTF swing plan. One plan card per H4 point of interest; every later stage is a reply in its thread.

The trade card (a reply in the plan's thread) is stored as the setup's root card, so the executor's fill, partial, stop-move and close replies thread under it.
Every function here is best effort: a Telegram or Redis failure is logged and never reaches planning or execution.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from html import escape
from typing import Any

from app.autotrade import swing_narrative

log = logging.getLogger(__name__)

CARD_MARKER = "HTF SWING"
_TTL_SECONDS = 21 * 86400


def stages_key(symbol: str) -> str:
  """Written by the Analysis Engine (analysis-engine/internal/transport/redis/swingstages.go)."""
  return f"analysis:swing_stages:{symbol.upper()}"


def thread_key(poi_id: str) -> str:
  return f"swing:card:{poi_id}"


def setup_key(setup_id: str) -> str:
  return f"swing:setup:{setup_id}"


def is_swing_card(card: Mapping[str, Any] | None) -> bool:
  return bool(card) and CARD_MARKER in str(card.get("text") or "")


def _text(raw: Any) -> str:
  return raw.decode() if isinstance(raw, bytes) else str(raw)


async def _load_json(client: Any, key: str) -> dict | None:
  raw = await client.get(key)
  if raw is None:
    return None
  try:
    value = json.loads(_text(raw))
  except (TypeError, ValueError):
    return None
  return value if isinstance(value, dict) else None


async def _send(text: str, *, reply_to: int | None = None) -> tuple[int, int] | None:
  """(chat id, message id) of a card sent to the owner, or None when Telegram is not configured or refused it."""
  from app.bot.client import send_scanner_root_card_with_retry
  from app.core.config import runtime_config

  owner = runtime_config.telegram.telegram_owner_id
  if not owner:
    return None
  try:
    message = await send_scanner_root_card_with_retry(text, reply_to=reply_to, chat_id=int(owner))
  except Exception:
    log.exception("swing card send failed")
    return None
  message_id = int(getattr(message, "message_id", 0) or 0)
  return (int(owner), message_id) if message_id else None


def _digits(symbol: str) -> int:
  from app.autotrade.setup_card import card_price_digits

  return card_price_digits(symbol)


async def _once(client: Any, token: str) -> bool:
  return bool(await client.set(f"swing:card_once:{token}", "1", nx=True, ex=_TTL_SECONDS))


def plan_card_text(ctx: Mapping[str, Any], symbol: str, digits: int) -> str:
  head = f"📋 <b>{escape(symbol)} {CARD_MARKER} PLAN: {escape(str(ctx.get('direction')))}</b> (not active yet)"
  return f"{head}\n\n{escape(swing_narrative.armed(ctx, digits))}"


def m30_card_text(ctx: Mapping[str, Any], symbol: str, digits: int) -> str:
  head = f"🔎 <b>{escape(symbol)} {CARD_MARKER}: M30 setup formed</b>"
  return f"{head}\n\n{escape(swing_narrative.m30_setup(ctx, digits))}"


def executing_card_text(
  ctx: Mapping[str, Any], symbol: str, digits: int, *, entries: list[float], stop: float, stop_pips: float,
  targets: list[tuple[float, float, str]], lots: float, risk_percent: float, ratios: list[float], narrative: str,
) -> str:
  buy = str(ctx.get("direction")) == "BUY"
  entry_text = " / ".join(f"{price:.{digits}f}" for price in entries)
  lines = [
    f"🟢 <b>{escape(symbol)} {CARD_MARKER}: {escape(str(ctx.get('direction')))} EXECUTING</b> (risk {risk_percent:g}%)",
    f"Entry: {entry_text} (M30 {'demand' if buy else 'supply'})",
    f"Stop: {stop:.{digits}f} (technical, {stop_pips:.0f} pips from worst fill)",
  ]
  for index, (price, r, label) in enumerate(targets, start=1):
    lines.append(f"TP{index} {price:.{digits}f} ({r:g}R) {escape(label)}".rstrip())
  split = "/".join(f"{ratio * 100:.0f}" for ratio in ratios)
  after = ", BE after TP1" if len(targets) > 1 else ""
  lines.append(f"Lots: {lots:.2f} ({risk_percent:g}% of equity)   Close {split}{after}")
  if narrative:
    lines.extend(["", escape(narrative)])
  return "\n".join(lines)


async def _ensure_plan_card(client: Any, ctx: Mapping[str, Any], symbol: str) -> dict | None:
  """The thread's root: the plan card, posted on the first stage seen for a point of interest."""
  poi_id = str(ctx.get("poi_id") or "")
  if not poi_id:
    return None
  card = await _load_json(client, thread_key(poi_id))
  if card is not None:
    return card
  if not await _once(client, f"plan:{poi_id}"):
    return None
  sent = await _send(plan_card_text(ctx, symbol, _digits(symbol)))
  if sent is None:
    await client.delete(f"swing:card_once:plan:{poi_id}")
    return None
  card = {"chat_id": sent[0], "message_id": sent[1]}
  await client.set(thread_key(poi_id), json.dumps(card), ex=_TTL_SECONDS)
  return card


async def _reply(client: Any, ctx: Mapping[str, Any], symbol: str, text: str, *, token: str) -> tuple[int, int] | None:
  card = await _ensure_plan_card(client, ctx, symbol)
  if not await _once(client, token):
    return None
  sent = await _send(text, reply_to=None if card is None else int(card["message_id"]))
  if sent is None:
    await client.delete(f"swing:card_once:{token}")
  return sent


async def post_executing(client: Any, match: Any, draft: Any, narrative: str) -> None:
  """The trade card, stored as the setup's root card so every later broker event replies under it."""
  try:
    from app.autotrade.setup_card import FORMING_ACTIVE_INDEX_KEY, save_forming_card

    ctx = match.swing or {}
    symbol = str(match.symbol).upper()
    plan = draft.plan
    entries = [float(price) for price in plan.entry.entry_prices()]
    text = executing_card_text(
      ctx, symbol, _digits(symbol), entries=entries, stop=float(plan.stop.price), stop_pips=draft.stop_pips,
      targets=[(float(price), r, label) for price, r, label, _ in draft.targets_r], lots=float(draft.lots),
      risk_percent=float(draft.risk_percent), ratios=[float(t.close_ratio) for t in plan.targets], narrative=narrative,
    )
    await client.set(
      setup_key(match.match_id),
      json.dumps({
        "context": ctx, "symbol": symbol, "entry_expires_at": plan.entry.expires_at, "valid_until": plan.expires_at,
      }),
      ex=_TTL_SECONDS,
    )
    sent = await _reply(client, ctx, symbol, text, token=f"executing:{match.match_id}")
    if sent is None:
      return
    await save_forming_card(client, match.match_id, chat_id=sent[0], message_id=sent[1], text=text)
    # The live-price tracker belongs to the intraday root card.
    await client.srem(FORMING_ACTIVE_INDEX_KEY, match.match_id)
  except Exception:
    log.exception("swing trade card failed setup_id=%s", getattr(match, "match_id", "?"))


async def post_closed(client: Any, ctx: Mapping[str, Any] | None, reason: str, *, symbol: str = "XAU") -> None:
  """The thread reply when a plan ends without (or before) a position."""
  try:
    if not isinstance(ctx, Mapping) or not ctx.get("poi_id"):
      return
    if await _load_json(client, thread_key(str(ctx["poi_id"]))) is None:
      return  # nothing was ever announced: an end is not news
    head = f"⌛ <b>{escape(symbol.upper())} {CARD_MARKER}: plan ended</b>"
    body = escape(swing_narrative.closed(ctx, reason, _digits(symbol)))
    await _reply(client, ctx, symbol.upper(), f"{head}\n{body}", token=f"closed:{ctx['poi_id']}:{ctx.get('setup_id') or ''}:{reason}")
  except Exception:
    log.exception("swing closed reply failed reason=%s", reason)


async def post_setup_ended(client: Any, setup_id: str, reason: str) -> None:
  """A published plan the executor ended unfilled (delivery's terminal card path): reply with the technical reason instead of deleting the card."""
  try:
    stored = await _load_json(client, setup_key(setup_id))
    if stored is None:
      return
    if "expired" in reason or reason == "reaction_stale":
      stale = int(stored.get("entry_expires_at") or 0) < int(stored.get("valid_until") or 0)
      reason = "reaction_stale" if stale else "setup_expired"
    await post_closed(client, stored.get("context"), reason, symbol=str(stored.get("symbol") or "XAU"))
  except Exception:
    log.exception("swing terminal reply failed setup_id=%s", setup_id)


async def process_swing_stages(client: Any, symbol: str) -> None:
  """Announce the armed, M30 and ended stages the Analysis Engine published for ``symbol``. A missing key means unavailable, never "no plan"."""
  try:
    raw = await client.get(stages_key(symbol))
    if raw is None:
      return
    from app.analysis_client.models import SwingStagesDocument
    from app.autotrade.swing_lane import count

    document = SwingStagesDocument.model_validate_json(_text(raw))
    for event in document.events:
      await count(client, symbol, event.kind, event.reason, once=event.key)
    for stage in document.stages:
      ctx = stage.model_dump(mode="json", exclude_none=True)
      poi_id, setup_id = stage.poi_id, stage.setup_id or ""
      if stage.stage == "armed":
        await count(client, symbol, "armed", once=poi_id)
        await _ensure_plan_card(client, ctx, symbol.upper())
      elif stage.stage == "m30_setup":
        await count(client, symbol, "m30_setup", once=setup_id or poi_id)
        text = m30_card_text(ctx, symbol.upper(), _digits(symbol))
        await _reply(client, ctx, symbol.upper(), text, token=f"m30:{setup_id or poi_id}")
      elif stage.stage == "ended":
        await count(client, symbol, "expired", stage.reason or "unknown", once=f"{setup_id or poi_id}:{stage.reason}")
        await post_closed(client, ctx, stage.reason or "unknown", symbol=symbol)
  except Exception:
    log.exception("swing stage processing failed symbol=%s", symbol)
