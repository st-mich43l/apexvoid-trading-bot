#!/usr/bin/env python3
"""PR-PAR1c: what the September executor would have done with a TradePlan v8, on M1 bid bars. One model for both sides.

The rules are the executor's at commit 7a66207 (``TradePlanExecutionEngine``, ``TradePlanRuntime``), and two are read off the September broker orders:

  entry    ``market``: at the quote, never past TP1 and never worse than ``order_price`` +/- ``max_slippage_ticks``; it keeps waiting until the entry expires.
           ``market_watch``: at the quote when the spread range overlaps the zone. Ladders: a leg declared ``market`` (or a limit already marketable) fills at the
           quote under the same slippage cap, the others rest at their price.
  RISK     an XAU ladder gets a resting leg 15 pips from the stop when the plan declares none (from the first date the broker shows one). A declared
           ``entry.risk_leg`` is used as it is.
  cancel   an unfilled leg stays until the position first closes something (42 of 43 September cancels); a plan with nothing filled ends at its entry expiry.
  exits    one stop for every leg (server side); targets are market closes of ``close_ratio`` of what is open, the shallowest leg first; break-even and trail
           exactly as the plan's ``management`` says.

Bars are bid bars: a buy fills at bid + spread and exits at bid, a sell fills at bid and exits at bid + spread. A bar that reaches the stop and a target counts
as the stop unless ``tp_first``. A leg that fills inside a bar cannot take a target on that bar. R is money over money at risk on what actually filled:
``sum(weight * move) / sum(weight * |fill - initial stop|)``.

The only free constants are :class:`Params`; ``par1_calibrate.py`` picks them on 1-18 September and every plan of either side is run with the same values.

  python par1_model.py --selftest
"""

from __future__ import annotations

import bisect
import sys
from dataclasses import asdict, dataclass, field

TICK = 0.01
PIP = 0.1
RISK_LEG_DISTANCE = 1.5
LADDERS = ("limit_ladder", "market_with_limit_scale")


@dataclass(frozen=True)
class Params:
  spread: float = 0.30
  delay: int = 0  # seconds between publication and the first quote the executor acts on
  tp_first: bool = False  # a bar that reaches both: target before stop
  risk_weight: float = 0.5  # RISK leg volume as a share of the plan's own volume (broker orders)
  risk_since: int = 0  # first publication time that gets an injected RISK leg

  def describe(self) -> str:
    return ", ".join(f"{k}={v}" for k, v in asdict(self).items())


@dataclass
class Spec:
  direction: str
  at: int
  expires: int
  kind: str
  legs: list[tuple[str, float | None, float, str | None]]  # id, price, weight, order_type
  stop: float
  targets: list[tuple[float, float]]
  zone: tuple[float, float] | None = None
  order_price: float | None = None
  max_slip: float | None = None
  be_index: int = -1
  be_buffer: float = 0.06
  trail: tuple[int, int] | None = None
  declared_risk: float | None = None  # the plan's own RISK leg price


@dataclass
class Result:
  filled: bool = False
  r: float = 0.0
  pips: float = 0.0
  entry: float = 0.0
  filled_at: int = 0
  closed_at: int = 0
  outcome: str = "not_filled"
  targets_booked: int = 0
  legs: list[str] = field(default_factory=list)


def spec_from_plan(plan: dict, at: int | None = None) -> Spec:
  """``at`` is when the executor could first see the plan: ``published_at`` (Python replay) or ``created_at`` (the Go plan path, stamped at the bar close)."""
  entry, management = plan["entry"], plan["management"]
  targets = [(float(t["price"]), float(t["close_ratio"])) for t in plan["targets"]]
  index = {t["target_id"]: i for i, t in enumerate(plan["targets"])}
  kind = entry["type"]
  if kind in LADDERS:
    ratios = (plan.get("sizing") or {}).get("leg_ratios") or []
    legs = [(leg["leg_id"], float(leg["price"]), float(ratios[i] if i < len(ratios) else leg["volume_ratio"]), leg.get("order_type"))
            for i, leg in enumerate(entry["legs"])]
  else:
    price = entry.get("order_price")
    legs = [("L1", float(price) if price is not None else None, 1.0, None)]
  slip = entry.get("max_slippage_ticks")
  trail = None
  if management.get("trail_after_target_id") and management.get("trail_to_target_id"):
    trail = (index[management["trail_after_target_id"]], index[management["trail_to_target_id"]])
  risk = entry.get("risk_leg")
  return Spec(
    direction=plan["analysis"]["direction"], at=int(at if at is not None else plan.get("published_at") or plan["created_at"]),
    expires=int(entry.get("expires_at") or plan["expires_at"]), kind=kind, legs=legs, stop=float(plan["stop"]["price"]), targets=targets,
    zone=(float(entry["zone_low"]), float(entry["zone_high"])) if entry.get("zone_low") is not None else None,
    order_price=float(entry["order_price"]) if entry.get("order_price") is not None else None,
    max_slip=None if slip is None else slip * TICK, be_index=index.get(management.get("be_after_target_id"), -1),
    be_buffer=float(management.get("be_buffer_ticks") or 0) * TICK, trail=trail, declared_risk=float(risk["price"]) if risk else None,
  )


def _submit(spec: Spec, o: float, h: float, low: float, spread: float):
  """One bar's quotes against the plan's entry rule. Returns ([(leg, fill price, inside the bar)], [resting legs]) or None to keep waiting.
  Everything is mirrored into "buy" space: ``sign * price``, so a lower number is always a better fill."""
  sign = 1 if spec.direction == "BUY" else -1
  quote_open = sign * (o + spread if sign > 0 else o)  # the price an entry pays at the open
  best = sign * (low + spread if sign > 0 else h)  # the best entry quote inside the bar

  def reach(ceiling: float):
    if quote_open <= ceiling:
      return quote_open, False
    return (ceiling, True) if best <= ceiling else None

  if spec.kind == "market_watch":
    if spec.zone is None:
      return None
    ask_low, ask_high, bid_low, bid_high = low + spread, h + spread, low, h
    if ask_high < spec.zone[0] or bid_low > spec.zone[1]:
      return None
    ask, bid = o + spread, o
    if ask >= spec.zone[0] and bid <= spec.zone[1]:
      price, inside = (ask if sign > 0 else bid), False
    elif bid > spec.zone[1]:  # came down into the zone
      price, inside = (spec.zone[1] + spread if sign > 0 else spec.zone[1]), True
    else:  # came up into it
      price, inside = (spec.zone[0] if sign > 0 else spec.zone[0] - spread), True
    return [(spec.legs[0], price, inside)], []
  if spec.kind == "market":
    ceilings = [sign * spec.targets[0][0] - TICK] if spec.targets else []
    if spec.order_price is not None and spec.max_slip is not None:
      ceilings.append(sign * spec.order_price + spec.max_slip)
    if not ceilings:
      return [(spec.legs[0], sign * quote_open, False)], []
    hit = reach(min(ceilings))
    return None if hit is None else ([(spec.legs[0], sign * hit[0], hit[1])], [])
  if spec.kind == "single_limit":
    return [], [spec.legs[0]]
  marketable = [leg for leg in spec.legs if leg[3] == "market" or (leg[3] is None and sign * leg[1] >= quote_open)]
  price, inside = quote_open, False
  if marketable and spec.max_slip is not None:
    hit = reach(min(sign * leg[1] for leg in marketable) + spec.max_slip)
    if hit is None:
      return None
    price, inside = hit
  return [(leg, sign * price, inside) for leg in marketable], [leg for leg in spec.legs if leg not in marketable]


def simulate(spec: Spec, bars: list[list[float]], params: Params, times: list[int] | None = None, expiry_cap: int | None = None) -> Result:
  sign = 1 if spec.direction == "BUY" else -1
  spread, start = params.spread, spec.at + params.delay
  expires = spec.expires if expiry_cap is None else min(spec.expires, spec.at + expiry_cap)
  result = Result()
  legs: list[dict] = []  # filled: id, fill, weight, left, risk
  resting: list[tuple] = []  # id, price, weight, risk
  stop, submitted, moved = spec.stop, False, False
  next_target, booked_index = 0, -1
  money = at_risk = volume = move = 0.0
  first = bisect.bisect_left(times if times is not None else [b[0] for b in bars], start - start % 60)

  def add(leg_id: str, price: float, weight: float, risk: bool, t: float, inside: bool) -> None:
    nonlocal at_risk
    if (price - spec.stop) * sign <= 0:  # filled beyond the stop: the broker closes it at once, nothing is risked that the plan declared
      return
    legs.append({"id": leg_id, "fill": price, "weight": weight, "left": weight, "risk": risk, "inside": int(t) if inside else -1})
    at_risk += weight * abs(price - spec.stop)
    if not result.filled:
      result.filled, result.filled_at = True, int(t)

  def close(leg: dict, size: float, price: float) -> None:
    nonlocal money, volume, move
    money += size * (price - leg["fill"]) * sign
    move += size * (price - leg["fill"]) * sign
    volume += size
    leg["left"] -= size

  def finish(t: float, outcome: str) -> Result:
    result.closed_at, result.outcome, result.targets_booked = int(t), outcome, booked_index + 1
    if result.filled:
      result.r = money / at_risk if at_risk else 0.0
      result.pips = move / volume / PIP if volume else 0.0
      total = sum(leg["weight"] for leg in legs)
      result.entry = sum(leg["fill"] * leg["weight"] for leg in legs) / total
      result.legs = [leg["id"] for leg in legs]
    return result

  for t, o, h, low, c, *_ in bars[first:]:
    if not submitted:
      if t >= expires:
        return finish(t, "not_filled")
      decision = _submit(spec, o, h, low, spread)
      if decision is None:
        continue
      submitted = True
      for leg, price, inside in decision[0]:
        add(leg[0], price, leg[2], False, t, inside)
      resting = [(leg[0], leg[1], leg[2], False) for leg in decision[1]]
      if len(spec.legs) > 1 and spec.kind in LADDERS:
        price = spec.declared_risk
        if price is None and spec.at >= params.risk_since:
          price = spec.stop + sign * RISK_LEG_DISTANCE
        if price is not None:
          resting.append(("RISK", price, params.risk_weight, True))
    # resting limits: a buy fills when the ask reaches its price, at the open if it is already through it
    ask_reach = (low + spread) if sign > 0 else h
    open_quote = (o + spread) if sign > 0 else o
    for leg in list(resting):
      if (ask_reach - leg[1]) * sign <= 0:
        resting.remove(leg)
        through = (open_quote - leg[1]) * sign <= 0
        add(leg[0], open_quote if through else leg[1], leg[2], leg[3], t, not through)
    open_legs = [leg for leg in legs if leg["left"] > 1e-9]
    if not open_legs:
      if not result.filled and t >= expires:
        return finish(t, "not_filled")
      continue

    adverse = low if sign > 0 else h + spread
    favourable = h if sign > 0 else low + spread
    exit_open = o if sign > 0 else o + spread
    stopped = (adverse - stop) * sign <= 0
    stop_outcome = "tp_then_stop" if booked_index >= 0 else "stop"

    def stop_all() -> None:
      for leg in [x for x in legs if x["left"] > 1e-9]:
        gapped = leg["inside"] != int(t) and (exit_open - stop) * sign < 0
        close(leg, leg["left"], exit_open if gapped else stop)

    if stopped and not params.tp_first:
      stop_all()
      return finish(t, stop_outcome)

    booked_now = False
    while next_target < len(spec.targets):
      price, ratio = spec.targets[next_target]
      eligible = [leg for leg in legs if leg["left"] > 1e-9 and leg["inside"] != int(t)]
      if not eligible or (favourable - price) * sign < 0:
        break
      reference = [leg for leg in legs if not leg["risk"]] or legs
      fill = sum(leg["fill"] * leg["weight"] for leg in reference) / sum(leg["weight"] for leg in reference)
      if (price - fill) * sign <= 0:
        next_target += 1
        continue
      resting = []
      left = sum(leg["left"] for leg in legs)
      share = ratio / sum(r for _, r in spec.targets[next_target:])
      size = left if next_target == len(spec.targets) - 1 else left * share
      for leg in sorted(eligible, key=lambda x: (x["risk"], -sign * x["fill"])):
        take = min(leg["left"], size)
        if take > 0:
          close(leg, take, price)
          size -= take
      booked_index, booked_now = next_target, True
      next_target += 1

    if all(leg["left"] <= 1e-9 for leg in legs):
      return finish(t, "all_targets")
    if stopped:
      stop_all()
      return finish(t, stop_outcome)
    if booked_now:  # protection moves after the close, so it acts from the next bar
      if not moved and spec.be_index >= 0 and booked_index >= spec.be_index:
        reference = [leg for leg in legs if not leg["risk"] and leg["left"] > 1e-9] or [leg for leg in legs if not leg["risk"]] or legs
        key = "left" if any(leg["left"] > 1e-9 for leg in reference) else "weight"
        fill = sum(leg["fill"] * leg[key] for leg in reference) / sum(leg[key] for leg in reference)
        desired = fill + sign * spec.be_buffer
        if (desired - stop) * sign > 0:
          stop, moved = desired, True
      target = None
      if spec.trail is not None:
        target = spec.trail[1] if booked_index >= spec.trail[0] else None
      elif len(spec.targets) > 2 and next_target - 3 >= 0:
        target = next_target - 3
      if target is not None and (spec.targets[target][0] - stop) * sign > 0:
        stop = spec.targets[target][0]
  if result.filled:
    last = bars[-1]
    for leg in [x for x in legs if x["left"] > 1e-9]:
      close(leg, leg["left"], last[4] if sign > 0 else last[4] + spread)
    return finish(last[0], "open_at_end")
  return finish(bars[-1][0] if bars else 0, "not_filled")


# ---------------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  p = Params(spread=0.2, risk_weight=0.5, risk_since=10**12)

  def spec(**over) -> Spec:
    base = dict(direction="BUY", at=60, expires=660, kind="market", legs=[("L1", 100.0, 1.0, None)], stop=95.0, targets=[(105.0, 0.5), (110.0, 0.5)],
                order_price=100.0, max_slip=1.0, be_index=0, be_buffer=0.06)
    base.update(over)
    return Spec(**base)

  def bar(t: int, o: float, h: float, low: float, c: float) -> list[float]:
    return [t, o, h, low, c, 1]

  # market buy pays the spread; TP1, then the runner stops at entry + buffer
  run = simulate(spec(), [bar(60, 100, 100.5, 99.5, 100), bar(120, 100, 105, 100, 105), bar(180, 105, 105, 99, 99)], p)
  assert run.filled and run.entry == 100.2 and run.outcome == "tp_then_stop" and run.targets_booked == 1
  assert round(run.r, 4) == round((0.5 * 4.8 + 0.5 * 0.06) / 5.2, 4)
  # nothing before publication counts
  assert simulate(spec(at=600, expires=660), [bar(60, 100, 101, 99, 100)], p).filled is False
  # slippage cap: price ran away and never came back inside the window
  assert simulate(spec(), [bar(60, 103, 104, 102, 103), bar(660, 100, 100, 99, 99)], p).filled is False
  back = simulate(spec(), [bar(60, 103, 103, 100.5, 101)], p)
  assert back.filled and back.entry == 101.0, "filled at the cap when the quote returns inside it"
  # a ladder: L1 market, L2 resting; L2 fills later and both are stopped
  ladder = spec(kind="market_with_limit_scale", legs=[("L1", 100.2, 0.8, "market"), ("L2", 98.0, 0.2, "limit")])
  run = simulate(ladder, [bar(60, 100, 100.5, 99.5, 100), bar(120, 100, 100, 94, 94)], p)
  assert run.outcome == "stop" and run.legs == ["L1", "L2"] and round(run.r, 4) == -1.0
  # the RISK leg rests 1.5 above the stop and fills before the stop does; a target cancels what is still resting
  risky = simulate(ladder, [bar(60, 100, 100.5, 99.5, 100), bar(120, 100, 100, 94, 94)], Params(spread=0.2, risk_since=0))
  assert risky.legs == ["L1", "L2", "RISK"] and round(risky.r, 4) == -1.0
  cancelled = simulate(ladder, [bar(60, 100, 100.5, 99.5, 100), bar(120, 100, 105, 100, 105), bar(180, 105, 111, 97, 100)], Params(spread=0.2, risk_since=0))
  assert cancelled.legs == ["L1"], "unfilled legs are cancelled at the first target"
  # shallow first: with two legs open, TP1 closes the worse (higher) fill
  two = simulate(ladder, [bar(60, 100, 100.5, 97, 98), bar(120, 98, 105, 98, 105), bar(180, 105, 105, 90, 90)], p)
  assert two.outcome == "tp_then_stop" and two.r > 0
  # sell mirrors: fills at bid, exits at ask
  sell = spec(direction="SELL", stop=105.0, targets=[(95.0, 1.0)], be_index=-1)
  run = simulate(sell, [bar(60, 100, 100.5, 99.5, 100), bar(120, 99, 99, 94.9, 95)], p)
  assert run.entry == 100.0 and run.outcome == "open_at_end", "the ask is 95.1: the 95.0 target is not reached"
  assert simulate(sell, [bar(60, 100, 100.5, 99.5, 100), bar(120, 99, 99, 94.8, 95)], p).outcome == "all_targets"
  # one bar holds stop and target: the stop, unless tp_first
  both = [bar(60, 100, 100.5, 99.5, 100), bar(120, 100, 111, 94, 100)]
  assert simulate(spec(), both, p).outcome == "stop" and simulate(spec(), both, Params(spread=0.2, tp_first=True, risk_since=10**12)).outcome == "all_targets"
  # a plan JSON as both replays write it
  plan = {
    "analysis": {"direction": "BUY"}, "created_at": 0, "published_at": 60, "expires_at": 900,
    "entry": {"type": "limit_ladder", "zone_low": None, "zone_high": None, "order_price": None, "max_slippage_ticks": 10, "expires_at": 660,
              "legs": [{"leg_id": "L1", "price": "100", "volume_ratio": "0.8"}, {"leg_id": "L2", "price": "99", "volume_ratio": "0.2"}],
              "risk_leg": {"price": "96.5", "lots": "0.05"}},
    "stop": {"price": "95"}, "targets": [{"target_id": "TP1", "price": "105", "close_ratio": "1"}],
    "management": {"be_after_target_id": "TP1", "be_buffer_ticks": 6}, "sizing": {"leg_ratios": ["0.6", "0.4"]},
  }
  made = spec_from_plan(plan)
  assert made.at == 60 and made.expires == 660 and made.legs[0][2] == 0.6 and made.declared_risk == 96.5 and made.max_slip == 0.1
  print("selftest ok")


if __name__ == "__main__":
  if "--selftest" in sys.argv:
    selftest()
  else:
    sys.exit(__doc__)
