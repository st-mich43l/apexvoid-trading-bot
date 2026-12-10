"""PR-SW1: the written technical analysis of an HTF swing plan, one function per stage (armed, M30 setup, executed, closed).

Deterministic prose from ``technical_context.swing`` (and, for the trade card, the plan's own legs, stop, targets and lots). No model writes it and nothing is
recomputed: a sentence whose fact is missing is dropped, never guessed. The text is technical analysis only (levels, zones, liquidity, structure, premium/
discount, targets). Prices are printed with the instrument's digits; a result is written "Result: N pips win/loss". Plain text: the caller escapes it for HTML.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

_PATTERNS = {
  "wick_rejection": "a wick rejection",
  "strong_reclaim": "a strong reclaim",
  "engulfing": "an engulfing candle",
  "sweep_reclaim": "a liquidity sweep and reclaim",
}


def price(value: Any, digits: int) -> str | None:
  if isinstance(value, bool) or not isinstance(value, (int, float)):
    return None
  return f"{float(value):.{max(0, int(digits))}f}"


def day(ts: Any) -> str | None:
  """'3 Dec' (UTC) for a bar's open time."""
  if not isinstance(ts, int) or ts <= 0:
    return None
  moment = datetime.fromtimestamp(ts, tz=timezone.utc)
  return f"{moment.day} {moment.strftime('%b')}"


def _section(value: Any) -> Mapping[str, Any]:
  return value if isinstance(value, Mapping) else {}


def _is_buy(ctx: Mapping[str, Any]) -> bool:
  return str(ctx.get("direction", "")).upper() == "BUY"


def _band(low: Any, high: Any, digits: int) -> str | None:
  a, b = price(low, digits), price(high, digits)
  return None if a is None or b is None else f"{a}–{b}"


def _join(sentences: Sequence[str | None]) -> str:
  return " ".join(s for s in sentences if s)


def _zone_name(ctx: Mapping[str, Any]) -> str:
  return "demand" if _is_buy(ctx) else "supply"


def d1_text(ctx: Mapping[str, Any], digits: int) -> str:
  d1 = _section(ctx.get("d1"))
  buy = _is_buy(ctx)
  bias = d1.get("bias")
  structure = None
  if bias == "bullish":
    structure = "Bullish structure (higher highs and higher lows)."
  elif bias == "bearish":
    structure = "Bearish structure (lower highs and lower lows)."
  broke, protected = price(d1.get("break_level"), digits), price(d1.get("protected"), digits)
  last_break = None
  if broke and protected:
    last_break = f"The last D1 break was through {broke}; the protected {'low' if buy else 'high'} is {protected}."
  elif broke:
    last_break = f"The last D1 break was through {broke}."
  pd = d1.get("pd")
  location = None
  if isinstance(pd, (int, float)) and not isinstance(pd, bool):
    half = "discount half" if pd < 0.5 else "premium half" if pd > 0.5 else "middle"
    location = f"Price is in the {half} of the D1 range ({pd:.2f})"
  draw = _section(d1.get("draw"))
  draw_price, draw_label = price(draw.get("price"), digits), str(draw.get("label") or "")
  draw_text = None
  if draw_price and draw_label:
    draw_text = f"the draw is the untaken {_draw_name(draw)} at {draw_price}"
  if location and draw_text:
    third = f"{location}, and {draw_text}."
  elif location:
    third = f"{location}."
  elif draw_text:
    third = f"{draw_text[0].upper()}{draw_text[1:]}."
  else:
    third = None
  return _join([structure, last_break, third])


def _draw_name(level: Mapping[str, Any]) -> str:
  source = str(level.get("source") or "")
  buy_side = {
    "pdh": "previous daily high or low", "pwh": "weekly high or low", "swing_high": "D1 swing", "equal_highs": "equal highs or lows",
  }
  frame = str(level.get("frame") or "")
  name = buy_side.get(source, "level")
  return name if source != "equal_highs" else f"{frame} {name}".strip()


def armed(ctx: Mapping[str, Any], digits: int = 2) -> str:
  """The plan card body: no order, what is waited for and what makes it wrong."""
  h4 = _section(ctx.get("h4"))
  buy = _is_buy(ctx)
  zone = _band(h4.get("low"), h4.get("high"), digits)
  d1_line = d1_text(ctx, digits)
  h4_line = None
  if zone:
    broke = day(h4.get("break_time"))
    origin = f", the base that launched the {broke} break" if broke else ""
    h4_line = f"The pullback is approaching the fresh H4 {_zone_name(ctx)} at {zone}{origin}."
  plan = None
  if zone:
    plan = (
      f"Wait for price to tap the H4 {_zone_name(ctx)} and for M30 to break back {'above its last lower high' if buy else 'below its last higher low'}."
      " Then execute on an M5 confirmation inside the M30 entry zone."
    )
  distal = price(h4.get("distal"), digits)
  invalidation = None
  if distal:
    invalidation = f"an H4 close {'below' if buy else 'above'} {distal}, or the D1 bias flipping."
    thesis = price(ctx.get("invalidation"), digits)
    if thesis:
      invalidation += f" If triggered, the thesis is wrong {'below' if buy else 'above'} {thesis}."
  lines = ["Analysis"]
  if d1_line:
    lines.append(f"D1: {d1_line}")
  if h4_line:
    lines.append(f"H4: {h4_line}")
  if plan:
    lines.append(f"Plan: {plan}")
  if invalidation:
    lines.append(f"Invalidation: {invalidation}")
  in_view = _targets_in_view(ctx, digits)
  if in_view:
    lines.append(f"Targets in view: {in_view}.")
  return "\n".join(lines)


def _targets_in_view(ctx: Mapping[str, Any], digits: int) -> str | None:
  names: list[str] = []
  for target in ctx.get("targets") or []:
    label = str(_section(target).get("label") or "")
    if label:
      names.append(label)
  if not names:
    draw = _section(_section(ctx.get("d1")).get("draw"))
    label = str(draw.get("label") or "")
    if label:
      names.append(label)
  return ", then ".join(names) or None


def m30_setup(ctx: Mapping[str, Any], digits: int = 2) -> str:
  """The thread reply when the M30 trigger formed: the entry zone and the stop are now fixed."""
  m30 = _section(ctx.get("m30"))
  buy = _is_buy(ctx)
  sentences: list[str | None] = []
  protected = price(m30.get("protected"), digits)
  if day(m30.get("touch_time")) and protected:
    sentences.append(f"Price tapped the H4 {_zone_name(ctx)} on {day(m30.get('touch_time'))} and turned from {protected}.")
  if m30.get("swept") is True:
    level = price(m30.get("swept_level"), digits)
    sentences.append(
      f"The turn swept {'sell' if buy else 'buy'}-side liquidity at {level}." if level else "The turn swept liquidity first."
    )
  elif m30.get("swept") is False:
    sentences.append("No liquidity sweep preceded the turn.")
  choch = price(m30.get("choch_level"), digits)
  if choch:
    sentences.append(f"M30 broke structure {'above' if buy else 'below'} {choch}, confirming the pullback ended.")
  zone = _band(m30.get("zone_low"), m30.get("zone_high"), digits)
  if zone:
    sentences.append(f"The M30 entry zone is {zone}.")
  stop = price(ctx.get("stop"), digits)
  pips = ctx.get("stop_pips")
  if stop:
    tail = f", {pips:.0f} pips from the worst fill" if isinstance(pips, (int, float)) else ""
    sentences.append(f"The stop is fixed at {stop}{tail}.")
  sentences.append("Waiting for M5 confirmation at the zone.")
  return _join(sentences)


def confirmation_phrase(ctx: Mapping[str, Any], digits: int) -> str | None:
  m5 = _section(ctx.get("m5"))
  kind = str(m5.get("confirmation") or "")
  buy = _is_buy(ctx)
  if kind == "rejection_choch":
    level = price(m5.get("level"), digits)
    return f"a CHoCH {'above' if buy else 'below'} {level}" if level else "a CHoCH"
  return _PATTERNS.get(kind)


def executed(ctx: Mapping[str, Any], digits: int = 2, *, quality: float | None = None) -> str:
  """The analysis of the trade card: why the zone held, what confirmed it, why the stop and the targets are where they are."""
  d1 = _section(ctx.get("d1"))
  m30 = _section(ctx.get("m30"))
  buy = _is_buy(ctx)
  sentences: list[str | None] = []
  protected = price(m30.get("protected"), digits)
  if d1.get("bias") and protected:
    sweep = ""
    if m30.get("swept") is True and price(m30.get("swept_level"), digits):
      sweep = f" and swept {price(m30.get('swept_level'), digits)}"
    sentences.append(f"D1 {d1['bias']}, H4 {_zone_name(ctx)} respected: price tapped {protected}{sweep}.")
  choch = price(m30.get("choch_level"), digits)
  if choch:
    sentences.append(f"M30 broke structure {'above' if buy else 'below'} {choch}, confirming the pullback ended.")
  phrase = confirmation_phrase(ctx, digits)
  if phrase:
    sentences.append(f"M5 confirmed in the zone with {phrase}.")
  if price(ctx.get("stop"), digits):
    sentences.append(
      f"The stop sits {'below' if buy else 'above'} the H4 {_zone_name(ctx)} and the M30 protected {'low' if buy else 'high'}, where the HTF thesis is invalid."
    )
  labels = [str(_section(t).get("label") or "") for t in (ctx.get("targets") or [])]
  labels = [label for label in labels if label]
  if labels:
    sentences.append(f"The targets are the resting levels ahead: {'; '.join(labels)}.")
  text = _join(sentences)
  marks = _quality_marks(ctx)
  if quality is not None:
    text += f"\nQuality: {quality:.2f}" + (f" ({marks})" if marks else "")
  return f"Analysis\n{text}" if text else ""


def _quality_marks(ctx: Mapping[str, Any]) -> str:
  d1 = _section(ctx.get("d1"))
  m30 = _section(ctx.get("m30"))
  m5 = _section(ctx.get("m5"))
  marks: list[str] = []
  if m30.get("swept") is True:
    marks.append("sweep ✓")
  if m5.get("confirmation") == "rejection_choch":
    marks.append("M5 CHoCH ✓")
  pd = d1.get("pd")
  if isinstance(pd, (int, float)) and not isinstance(pd, bool):
    marks.append(f"{'discount' if pd < 0.5 else 'premium'} {pd:.2f}")
  return ", ".join(marks)


ENDED_REASONS = {
  "ran_away": "Price reached the first target without an entry, so the move left without us.",
  "poi_failed": "Price closed through the H4 zone before M30 turned, so the zone failed.",
  "reaction_stale": "The M5 confirmation is too old to enter; the plan waits for a fresh one.",
  "d1_bias_flipped": "The D1 structure turned against the plan.",
  "setup_expired": "The setup's time window ended.",
  "invalidated_after_trigger": "Price closed beyond the invalidation, so the thesis is wrong.",
}


def closed(ctx: Mapping[str, Any], reason: str, digits: int = 2) -> str:
  """The thread reply when a plan ends before (or without) a position: the reason in technical terms."""
  text = ENDED_REASONS.get(str(reason))
  if text is None:
    text = f"The setup ended ({str(reason).replace('_', ' ')})."
  level = price(ctx.get("invalidation"), digits)
  if reason == "invalidated_after_trigger" and level:
    text = f"Price closed beyond {level}, so the thesis is wrong."
  return text


def result_line(pips: float | None) -> str | None:
  """'Result: 120 pips win' / 'Result: 80 pips loss' (never the "+N pips" form)."""
  if pips is None:
    return None
  if round(pips) == 0:
    return "Result: 0 pips"
  return f"Result: {abs(round(pips))} pips {'win' if pips > 0 else 'loss'}"
