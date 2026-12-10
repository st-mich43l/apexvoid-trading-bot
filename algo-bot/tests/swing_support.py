"""Builders shared by the PR-SW1 HTF swing tests: a Go-shaped swing analysis, the match it rides on, and the plan built from them."""
from __future__ import annotations

from app.autotrade import swing_lane
from app.autotrade.strategy_match import StrategyMatch
from app.autotrade.swing_config import SwingSettings

NOW = 1_790_000_000
RATIOS = {1: (1.0,), 2: (0.6, 0.4), 3: (0.5, 0.3, 0.2)}
DIGITS = 2
PIP = 0.1
PIP_VALUE = 10.0
M30_LOW, M30_HIGH = 4000.0, 4006.0


def swing_context(direction: str = "BUY", *, stop_pips: float = 250.0, targets: int = 3, stage: str = "executable") -> dict:
  """A swing analysis whose stop sits ``stop_pips`` from the M30 zone's proximal edge."""
  buy = direction == "BUY"
  proximal = M30_HIGH if buy else M30_LOW
  sign = 1.0 if buy else -1.0
  stop = round(proximal - sign * stop_pips * PIP, 2)
  risk = stop_pips * PIP
  published = [
    {"price": round(proximal + sign * risk * r, 2), "r": r, "label": label, "source": source, "frame": frame}
    for r, label, source, frame in (
      (1.2, "H4 swing", "h4_swing", "H4"), (2.1, "previous day extreme", "previous_day", "D1"), (3.4, "D1 draw on liquidity", "d1_draw", "D1"),
    )
  ][-targets:]
  return {
    "stage": stage,
    "direction": direction,
    "poi_id": f"poi-{direction.lower()}-1",
    "setup_id": f"setup-{direction.lower()}-1",
    "d1": {
      "bias": "bullish" if buy else "bearish", "break_level": 4050.0, "break_time": NOW - 400_000, "protected": round(stop - sign * 20, 2),
      "range_low": 3900.0, "range_high": 4150.0, "pd": 0.42, "draw": {"price": published[-1]["price"], "label": "D1 draw on liquidity",
        "source": "d1_draw", "frame": "D1"},
    },
    "h4": {
      "low": 3998.0 if buy else 4000.0, "high": 4006.0 if buy else 4008.0, "proximal": proximal,
      "distal": 3998.0 if buy else 4008.0, "strength": "strong", "anchor_time": NOW - 200_000, "break_level": 4030.0, "break_time": NOW - 180_000,
    },
    "m30": {
      "touch_time": NOW - 20_000, "swept": True, "swept_level": 3999.0, "sweep_source": "m30_swing", "choch_level": 4009.0, "choch_time": NOW - 9_000,
      "choch_body_atr": 1.3, "protected": round(stop + sign * 1, 2), "protected_time": NOW - 12_000, "zone_low": M30_LOW, "zone_high": M30_HIGH,
      "zone_widened": False,
    },
    "m5": {"touch_time": NOW - 900, "confirmation": "rejection_choch", "confirmation_time": NOW - 300, "level": 4007.0},
    "stop": stop,
    "stop_pips": stop_pips,
    "invalidation": round(stop + sign * 0.5, 2),
    "targets": published,
    "valid_until": NOW + 30_000,
    "atr": {"d1": 60.0, "h4": 22.0, "m30": 7.0, "m5": 2.5},
  }


def swing_match(direction: str = "BUY", *, match_id: str | None = None, **context) -> StrategyMatch:
  swing = swing_context(direction, **context)
  return StrategyMatch(
    version=1, match_id=match_id or f"htfswing-{direction.lower()}-1", symbol="XAU", source_tf="M5", event_ts=str(NOW - 300), issued_at=NOW - 240,
    expires_at=NOW + 30_000, strategy="HTF Swing", strategy_mode="htf_swing", direction=direction, key_level=4003.0, entry_low=M30_LOW,
    entry_high=M30_HIGH, current_price=4008.0, confluence=3, reasons=("htf_swing_d1_bias", "htf_swing_h4_poi"), atr=2.5,
    structure_swing=swing["stop"], targets_pips=(), family="htf_swing", thesis_id=f"thesis-{direction.lower()}-1",
    structural_zone_id=f"technique:htf_swing:{direction.lower()}:1:2",
    go_invalidation_price=swing["stop"], swing=swing,
  )


def build(direction: str = "BUY", *, bid: float, ask: float, equity: float = 10_000.0, match: StrategyMatch | None = None, **context):
  return swing_lane.build_swing_plan(
    match or swing_match(direction, **context), bid=bid, ask=ask, account_equity=equity, pip_size=PIP, pip_value_per_lot=PIP_VALUE,
    price_digits=DIGITS, max_volume=100_000_000, max_spread_ticks=60, ratio_table=RATIOS, settings=SwingSettings(enabled=True),
    entry_expires_at=NOW + 3_000, now=NOW,
  )


def executor_cases() -> dict[str, dict]:
  """The plans the executor test replays: every entry shape, 250 and 400 pip stops, both directions."""
  cases: dict[str, dict] = {}
  for direction in ("BUY", "SELL"):
    buy = direction == "BUY"
    for stop_pips in (250.0, 400.0):
      for shape, price, targets in (
        ("ladder", 4008.0 if buy else 3998.0, 3),
        ("market_scale", 4005.0 if buy else 4001.0, 3),
        ("market", 4002.0 if buy else 4004.0, 2),
      ):
        bid, ask = (price - 0.2, price) if buy else (price, price + 0.2)
        draft = build(direction, bid=round(bid, 2), ask=round(ask, 2), stop_pips=stop_pips, targets=targets)
        cases[f"{direction.lower()}_{int(stop_pips)}_{shape}"] = {
          "equity": 10_000, "python_lots": str(draft.lots), "python_stop_pips": draft.stop_pips, "plan": draft.plan.to_dict(),
        }
  return cases
