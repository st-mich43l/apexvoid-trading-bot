#!/usr/bin/env python3
"""PR-PAR1c: calibrate the September execution model on the broker's deals, then compare Python and Go under it. Files in, one report out.

  Live      ``--deals``: ``ctrader-feed --export-deals`` (the broker's deals and orders). ``--books``: a read-only JSON export of ``auto_trade_results``.
  Python    ``--python FILE:FROM:TO`` (repeatable): ``par1_python_replay.py`` outputs, each used for the trading days FROM..TO.
  Go        ``--go-plans``: ``par1_go_plans.py`` over the same bars.
  Model     ``par1_model.py``. Its free constants are chosen on live plans of trading days 1-18 September and judged, untouched, on 21-30 September.

Pass criteria on the hold-out: same win/loss on >= 85% of matched plans, and total simulated R within 15% (or 3R) of the broker's.

  python par1_calibrate.py --selftest
  python par1_calibrate.py --deals deals.json --capture xau.json --python w1.json:2026-09-01:2026-09-04 ... --go-plans go-plans.jsonl \\
      --books books.json --out /tmp/par1c
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import itertools
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import par1_broker as broker_file  # noqa: E402
import par1_model as model  # noqa: E402
import par1_study as study  # noqa: E402

UTC = dt.timezone.utc
XAU = broker_file.XAU
MATCH_SECONDS = 30 * 60
MATCH_PRICE = 1.0
CALIBRATE = (dt.date(2026, 9, 1), dt.date(2026, 9, 18))
HOLD_OUT = (dt.date(2026, 9, 21), dt.date(2026, 9, 30))
SPIKE_DAY = dt.date(2026, 9, 24)
WEEKS = (("1-4 Sep", 1, 4), ("7-11 Sep", 7, 11), ("14-18 Sep", 14, 18), ("21-25 Sep", 21, 25), ("28-30 Sep", 28, 30))
GRID = {"spread": (0.2, 0.3, 0.4), "delay": (0, 60), "tp_first": (False, True)}
SAME_WIN_LOSS = 0.85


def between(day: dt.date, span: tuple[dt.date, dt.date]) -> bool:
  return span[0] <= day <= span[1]


def day_of(ts: float) -> dt.date:
  return broker_file.trading_day(ts)


def table(header: list[str], rows: list[list]) -> str:
  return study.table(header, rows)


def signed(value: float, digits: int = 1) -> str:
  return f"{value:+,.{digits}f}"


# ------------------------------------------------------------------------------------------------------------------------------------- inputs

def read_python(specs: list[str]) -> tuple[list[dict], list[dict], list[tuple[str, dt.date, dt.date]]]:
  plans, matches, sources = {}, {}, []
  for spec in specs:
    path, start, end = spec.rsplit(":", 2)
    first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for plan in data["plans"]:
      if first <= day_of(plan["published_at"]) <= last:
        plans.setdefault(plan["plan_id"], plan)
    for match in data["matches"]:
      if first <= day_of(match["issued_at"]) <= last:
        matches.setdefault(match["match_id"], match)
    sources.append((path, first, last))
  return sorted(plans.values(), key=lambda p: p["published_at"]), list(matches.values()), sources


def run(plan: dict, bars, times, params, at: int | None = None) -> model.Result:
  return model.simulate(model.spec_from_plan(plan, at), bars, params, times)


def go_at(plan: dict) -> int:
  return int(plan["created_at"])  # par1_go_plans stamps the simulated publication time, after the confirming bar closed


# ----------------------------------------------------------------------------------------------------------------------------------- matching

def entry_band(plan: dict) -> tuple[float, float]:
  entry = plan["entry"]
  prices = [float(leg["price"]) for leg in entry.get("legs") or []]
  if entry.get("zone_low") is not None:
    prices += [float(entry["zone_low"]), float(entry["zone_high"])]
  if entry.get("order_price") is not None:
    prices.append(float(entry["order_price"]))
  return (min(prices), max(prices)) if prices else (0.0, 0.0)


def match_live(live: list[dict], plans: list[dict]) -> dict[str, tuple[int, str]]:
  """Live plan id -> (replay plan index, how). The same plan id first; then the same direction, published within 30 minutes, entry inside the band."""
  by_id = {p["plan_id"]: i for i, p in enumerate(plans)}
  out, used = {}, set()
  for row in live:
    index = by_id.get(row["plan_id"])
    if index is not None and plans[index]["analysis"]["direction"] == row["direction"]:
      out[row["plan_id"]] = (index, "plan id")
      used.add(index)
  candidates = []
  for row in live:
    if row["plan_id"] in out:
      continue
    for i, plan in enumerate(plans):
      low, high = entry_band(plan)
      gap = abs(row["sent"] - plan["published_at"])
      if plan["analysis"]["direction"] == row["direction"] and gap <= MATCH_SECONDS and low - MATCH_PRICE <= row["entry"] <= high + MATCH_PRICE:
        candidates.append((gap, row["plan_id"], i))
  for _, plan_id, i in sorted(candidates):
    if plan_id not in out and i not in used:
      out[plan_id] = (i, "time and price")
      used.add(i)
  return out


def score(pairs: list[tuple[dict, model.Result | study.Trade]]) -> dict:
  """``pairs`` are (live plan row, simulated result). Same win/loss needs the simulation to have filled."""
  n = len(pairs)
  same = sum(sim.filled and (row["r"] > 0) == (sim_r(sim) > 0) for row, sim in pairs)
  live_r = sum(row["r"] for row, _ in pairs)
  total = sum(sim_r(sim) for _, sim in pairs if sim.filled)
  return {"n": n, "filled": sum(sim.filled for _, sim in pairs), "same": same, "rate": same / n if n else 0.0, "live_r": live_r, "sim_r": total,
          "error": total - live_r, "passes": n > 0 and same / n >= SAME_WIN_LOSS and abs(total - live_r) <= max(3.0, 0.15 * abs(live_r))}


def sim_r(sim) -> float:
  return sim.r if isinstance(sim, model.Result) else sim.net_r


def calibrate(live: list[dict], matched: dict, plans: list[dict], bars, times, base: model.Params) -> tuple[model.Params, list[tuple[model.Params, dict]]]:
  rows = [r for r in live if between(day_of(r["opened"]), CALIBRATE) and r["plan_id"] in matched and r["r"] is not None]
  tried = []
  for values in itertools.product(*GRID.values()):
    params = model.Params(**{**base.__dict__, **dict(zip(GRID, values))})
    result = score([(row, run(plans[matched[row["plan_id"]][0]], bars, times, params)) for row in rows])
    tried.append((params, result))
  best = max(tried, key=lambda item: (item[1]["same"], -abs(item[1]["error"])))
  return best[0], tried


# -------------------------------------------------------------------------------------------------------------------------- the live plan itself

def live_spec(row: dict, orders: list[dict], plan: dict) -> model.Spec:
  """The plan the broker actually received: its send time, legs and stop. Targets and management are the matched replay plan's, at the same R multiples."""
  base = model.spec_from_plan(plan)
  sign = 1 if row["direction"] == "BUY" else -1
  legs = sorted((o for o in orders if not o["client_order_id"].endswith(":RISK")), key=lambda o: o["client_order_id"])
  made = [(o["client_order_id"].rsplit(":", 1)[1], o.get("limit_price") or o.get("execution_price"), float(o["volume"]),
           "market" if o["type"] == "Market" else "limit") for o in legs]
  total = sum(m[2] for m in made)
  made = [(a, b, c / total, d) for a, b, c, d in made]
  first, stop = made[0][1], row["stop"]
  replay_first = base.legs[0][1] or base.order_price or entry_band(plan)[0 if sign > 0 else 1]
  risk = abs(replay_first - base.stop)
  targets = [(first + sign * abs(price - replay_first) / risk * abs(first - stop), ratio) for price, ratio in base.targets]
  risk_orders = [o for o in orders if o["client_order_id"].endswith(":RISK")]
  kind = "market_with_limit_scale" if len(made) > 1 or risk_orders else "market" if made[0][3] == "market" else "limit_ladder"
  return model.Spec(
    direction=row["direction"], at=int(row["sent"]), expires=int(row["sent"]) + base.expires - base.at, kind=kind,
    legs=made, stop=stop, targets=targets, max_slip=None, order_price=None, be_index=base.be_index, be_buffer=base.be_buffer, trail=base.trail,
    declared_risk=risk_orders[0].get("limit_price") if risk_orders else None,
  )


# ----------------------------------------------------------------------------------------------------------------------------------- sections

def inputs_section(args, data: dict) -> str:
  digest = lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
  files = [("broker deals and orders (not in the repository)", args.deals), ("M1 bars", args.capture), ("Go plans", args.go_plans), ("books", args.books)]
  files += [(f"Python replay {spec.rsplit(':', 2)[1]}..{spec.rsplit(':', 2)[2]}", spec.rsplit(":", 2)[0]) for spec in args.python]
  return "\n".join([
    f"Accounts in the deals file: 1 (…{data['account_id'] % 1000}). moneyDigits found (rows): {data['money_digits']}. "
    f"Export range {data['from'][:10]} → {data['to'][:10]}.", "",
    *[f"- {label}: `{Path(path).name}` sha256 `{digest(path)}…`" for label, path in files if path],
  ])


def anomaly_section(data: dict) -> str:
  spike = dt.date(2026, 9, 17)
  rows = [(p, c) for p in data["positions"] if p["lane"] == "other" and p["symbol_id"] == XAU for c in p["closing"] if day_of(c["ts"]) == spike]
  moves, residual = broker_file.cash_movements(data)
  near = [m for m in moves if day_of(m["ts"]) == spike]
  volumes = Counter(c["volume"] for _, c in rows)
  off = sum(abs((c["exit"] - c["entry"]) * (1 if p["direction"] == "BUY" else -1) * c["volume"] / 100
                - (c["net"])) > 0.001 * c["volume"] + 1 for p, c in rows)
  prefixes = Counter(p["client_order_id"].split("-")[0] for p, _ in rows)
  stamp = lambda ts: dt.datetime.fromtimestamp(ts, UTC).strftime("%H:%M:%S")
  bot_in_window = [p for p in data["positions"] if p["lane"] in ("auto", "go") and near and near[0]["ts"] <= p["opened"] <= near[-1]["ts"]]
  top = max(volumes, default=0)
  bot_max = max((c["volume"] for p in data["positions"] if p["lane"] in ("auto", "go") and p["symbol_id"] == XAU for c in p["closing"]), default=0)
  added, removed = sum(max(m["amount"], 0) for m in near), sum(min(m["amount"], 0) for m in near)
  return "\n".join([
    f"{len(rows)} XAU closes on 17 Sep that are not the bot's, net ${signed(sum(c['net'] for _, c in rows), 2)}.", "",
    f"- Account: the same one (every row of the file is one account id).",
    f"- Ids: client order ids start with {dict(prefixes)}; the bot's start with `v8:` or `av-manual:`.",
    f"- Sides: {dict(Counter(p['direction'] for p, _ in rows))}; opened {stamp(min(p['opened'] for p, _ in rows))}–{stamp(max(p['opened'] for p, _ in rows))} UTC.",
    f"- Volume units (cents of an ounce): {', '.join(f'{int(v):,} ×{n}' for v, n in volumes.most_common(3))}. {int(top):,} = {top / 100:,.0f} oz = {top / 10_000:g} lots; "
    f"the bot's largest XAU close in the export is {bot_max / 10_000:g} lot.",
    f"- Money scale: price move × volume/100 agrees with the broker's money (less commission) on {len(rows) - off} of {len(rows)} closes, so this is not a "
    f"moneyDigits or volume-unit reading error.",
    f"- Cash movements that day (balance changes no deal explains): " + "; ".join(f"{stamp(m['ts'])} {signed(m['amount'], 0)}" for m in near) + ".",
    f"- Bot auto/Go positions opened inside that window: {len(bot_in_window)}.",
    f"- Balance chain over the whole export: {len(moves)} cash movements, unexplained residual ${residual:.2f}.",
    "", f"Reading: orders that are not the bot's, placed while the balance was raised by ${added:,.0f} and then lowered by ${-removed:,.0f}. The money "
    "figures are correct as the broker booked them, but they are no strategy and no bot lane, so no lane total includes them.",
  ])


def lane_rows(rows: list[dict], lane: str, fx: bool) -> str:
  mine = [r for r in rows if r["lane"] == lane and (r["symbol_id"] != XAU) == fx]

  def line(label: str, chosen: list[dict]) -> list:
    wins = sum(r["net"] > 0 for r in chosen)
    known = [r["r"] for r in chosen if r["r"] is not None]
    return [label, len(chosen), f"{100 * wins / len(chosen):.0f}%" if chosen else "—", signed(sum(r["pips"] for r in chosen)),
            signed(sum(known), 1) if known else "—", signed(sum(r["net"] for r in chosen), 2)]

  body = []
  for label, first, last in WEEKS:
    body.append(line(label, [r for r in mine if first <= day_of(r["closed"]).day <= last and day_of(r["closed"]).month == 9]))
  month = [r for r in mine if day_of(r["closed"]).month == 9]
  body += [line("**September**", month), line("September without 24 Sep", [r for r in month if day_of(r["closed"]) != SPIKE_DAY])]
  return table(["trading days", "plans", "win", "pips", "R", "$"], body)


def calibration_section(live, matched, plans, matches, bars, times, params, tried, base) -> tuple[str, dict]:
  old = {s.key: s for s in study.python_setups({"plans": plans, "matches": matches})}
  old_by_index = [old[str(p.get("thesis_id") or p["plan_id"])] for p in plans]
  out, rows, verdict = [], [], {}
  for label, span in (("calibration 1–18 Sep", CALIBRATE), ("hold-out 21–30 Sep", HOLD_OUT)):
    chosen = [r for r in live if between(day_of(r["opened"]), span) and r["plan_id"] in matched and r["r"] is not None]
    before = score([(r, study.simulate(old_by_index[matched[r["plan_id"]][0]], bars)) for r in chosen])
    after = score([(r, run(plans[matched[r["plan_id"]][0]], bars, times, params)) for r in chosen])
    verdict[label] = after
    for name, s in (("before (first touch of the band)", before), ("after (executor model)", after)):
      rows.append([label, name, s["n"], s["filled"], f"{s['same']} ({100 * s['rate']:.0f}%)", signed(s["live_r"]), signed(s["sim_r"]), signed(s["error"])])
  out.append(table(["window", "model", "matched plans", "filled in sim", "same win/loss", "live R", "sim R", "sim − live"], rows))
  held = verdict["hold-out 21–30 Sep"]
  limit = max(3.0, 0.15 * abs(held["live_r"]))
  out.append("")
  out.append(f"**Hold-out: same win/loss {100 * held['rate']:.0f}% (needs ≥ {100 * SAME_WIN_LOSS:.0f}%), |sim − live| {abs(held['error']):.1f}R "
             f"(needs ≤ {limit:.1f}R): {'PASS' if held['passes'] else 'FAIL'}.**")
  if not held["passes"]:
    out.append("The model does not reproduce the broker well enough for an absolute reading. Python against Go below is a relative comparison under one shared "
               "model, not a forecast of what either would have earned.")
  spreads = [t[1] for t in tried]
  out.append("")
  out.append(f"Chosen on the calibration window only: {params.describe()}. Across the {len(tried)} settings tried there, same win/loss ran "
             f"{min(s['same'] for s in spreads)}–{max(s['same'] for s in spreads)} of {spreads[0]['n']} and sim R "
             f"{signed(min(s['sim_r'] for s in spreads))} to {signed(max(s['sim_r'] for s in spreads))}.")
  out.append(f"Read from the orders, not tuned: RISK leg {params.risk_weight:.2f}× the plan's volume, from "
             f"{dt.datetime.fromtimestamp(params.risk_since, UTC):%d %b}.")
  return "\n".join(out), verdict


def exits_section(data, live, matched, plans, bars, times, params) -> str:
  orders = broker_file.entry_orders(data)
  out = []
  for label, span in (("calibration", CALIBRATE), ("hold-out", HOLD_OUT)):
    chosen = [r for r in live if between(day_of(r["opened"]), span) and r["plan_id"] in matched and r["r"] is not None and r["stop"] is not None]
    causes, confusion, own, live_fed = Counter(), Counter(), [], []
    for row in chosen:
      plan = plans[matched[row["plan_id"]][0]]
      sim = run(plan, bars, times, params)
      fed = model.simulate(live_spec(row, orders[row["plan_id"]], plan), bars, params, times)
      own.append((row, sim))
      live_fed.append((row, fed))
      if sim.filled:
        confusion[(row["outcome"], sim.outcome)] += 1
      if sim.filled and (row["r"] > 0) == (sim.r > 0):
        continue
      if not sim.filled:
        causes["entry: the simulation never filled"] += 1
      elif abs(sim.entry - row["entry"]) > MATCH_PRICE or abs(sim.filled_at - row["opened"]) > 600:
        causes["entry: filled more than 10 pips or 10 minutes away"] += 1
      elif fed.filled and (row["r"] > 0) == (fed.r > 0):
        causes["replayed plan: the live stop or legs give the live result"] += 1
      else:
        causes["exit: same entry, different exit"] += 1
    fed_score = score(live_fed)
    out += [f"**{label}** ({len(chosen)} matched plans, {sum(causes.values())} misses)", "",
            table(["miss", "n"], [[k, n] for k, n in causes.most_common()]) if causes else "No miss.", "",
            f"Fed with what the broker actually received (send time, legs, stop; targets at the replay plan's R multiples): same win/loss "
            f"{fed_score['same']}/{fed_score['n']} ({100 * fed_score['rate']:.0f}%), sim R {signed(fed_score['sim_r'])} against live {signed(fed_score['live_r'])}. "
            "What is left there is the fill and exit model itself.", "",
            table(["live exit", "simulated exit", "plans"], [[a, b, n] for (a, b), n in confusion.most_common(10)]), ""]
  out.append("Exit names: `stop` = the broker's stop with no target booked; `tp_then_stop` = at least one target, then the (possibly moved) stop; "
             "`all_targets` = closed by targets; `closed_at_market` = market close at a loss (not a target).")
  return "\n".join(out)


def log_reasons(sources: list[tuple[str, dt.date, dt.date]], ids: set[str]) -> dict[str, str]:
  found: dict[str, str] = {}
  pattern = re.compile(r"reason(?:_code)?=([A-Za-z0-9_:.-]+)")
  for path, _, _ in sources:
    log = Path(path).with_suffix(".log")
    if not log.exists():
      continue
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
      reason = pattern.search(line)
      if reason:
        for key in ids:
          if key in line:
            found[key] = reason.group(1)
  return found


def coverage_section(live, matched, plans, matches, sources) -> str:
  by_match = {m["match_id"]: m for m in matches}
  missed = [r for r in live if r["plan_id"] not in matched]
  wanted = {r["plan_id"].split(":", 1)[1] for r in missed}
  reasons = log_reasons(sources, wanted & set(by_match))
  taken = {index for index, _ in matched.values()}
  rows = []
  for row in missed:
    key = row["plan_id"].split(":", 1)[1]
    same_side = [(abs(row["sent"] - p["published_at"]), i, p) for i, p in enumerate(plans) if p["analysis"]["direction"] == row["direction"]]
    near = sorted((x for x in same_side if x[0] <= MATCH_SECONDS), key=lambda x: (x[0], x[1]))
    inside = [x for x in same_side if entry_band(x[2])[0] - MATCH_PRICE <= row["entry"] <= entry_band(x[2])[1] + MATCH_PRICE and x[0] <= 6 * 3600]
    detected = [m for m in matches if m["direction"] == row["direction"] and abs(row["sent"] - m["issued_at"]) <= MATCH_SECONDS
                and m["entry_low"] - MATCH_PRICE <= row["entry"] <= m["entry_high"] + MATCH_PRICE]
    if key in by_match:
      reason, strategy = f"detected (same setup id), not published: {reasons.get(key, 'no reason logged')}", by_match[key]["strategy"]
    elif any(x[1] in taken for x in near if x in inside):
      reason, strategy = "one replay plan for two live plans", inside[0][2]["analysis"]["strategy"]
    elif detected:
      reason, strategy = "detected (other id), not published", detected[0]["strategy"]
    elif inside:
      reason, strategy = "timing: replay plan in the band 30 min–6 h away", min(inside, key=lambda x: (x[0], x[1]))[2]["analysis"]["strategy"]
    elif near:
      reason, strategy = "different band: replay plan within 30 min, elsewhere", "unknown"
    else:
      reason, strategy = "not detected", "unknown"
    rows.append((strategy, reason, row))
  grouped = defaultdict(list)
  for strategy, reason, row in rows:
    grouped[(strategy, reason)].append(row)
  body = [[s, why, len(v), signed(sum(r["r"] or 0 for r in v)), signed(sum(r["pips"] for r in v))]
          for (s, why), v in sorted(grouped.items(), key=lambda item: -len(item[1]))]
  how = Counter(h for _, h in matched.values())
  head = (f"{len(live) - len(missed)} of {len(live)} live auto XAU plans are reproduced ({100 * (len(live) - len(missed)) / len(live):.0f}%: {dict(how)}); "
          f"{len(missed)} are missed. The replay published {len(plans)} plans, {len(plans) - len(taken)} of them with no live twin.")
  note = ("The broker does not record a plan's strategy and the books start on 29 Sep, so a strategy is only known through a replay object; "
          "`unknown` means there is none. Per-strategy ΔR cannot include the unknown ones.")
  return "\n".join([head, "", table(["strategy", "reason", "live plans", "live R", "live pips"], body), "", note])


def side_line(label: str, items: list[tuple[dict, model.Result]]) -> list:
  filled = [r for _, r in items if r.filled]
  return [label, len(items), len(filled), f"{100 * sum(r.r > 0 for r in filled) / len(filled):.0f}%" if filled else "—",
          signed(sum(r.r for r in filled)), signed(sum(r.pips for r in filled))]


def compare_section(python: list, go: list, live: list[dict]) -> str:
  weeks, strategies = [], []
  groups = [(label, lambda d, a=first, b=last: d.month == 9 and a <= d.day <= b) for label, first, last in WEEKS]
  groups += [("**September**", lambda d: d.month == 9), ("September without 24 Sep", lambda d: d.month == 9 and d != SPIKE_DAY)]
  for label, chosen in groups:
    p = [x for x in python if chosen(day_of(x[0]["published_at"]))]
    g = [x for x in go if chosen(day_of(x[0]["created_at"]))]
    real = [r for r in live if chosen(day_of(r["opened"]))]
    a, b = side_line("", p), side_line("", g)
    weeks.append([label, len(real), signed(sum(r["r"] or 0 for r in real)), a[2], a[3], a[4], b[2], b[3], b[4],
                  signed(sum(r.r for _, r in g if r.filled) - sum(r.r for _, r in p if r.filled))])
  per = defaultdict(lambda: [0, 0.0, 0, 0.0, 0.0, 0.0])
  for plan, result in python:
    if result.filled and day_of(plan["published_at"]).month == 9:
      row = per[study.family_of(plan["analysis"]["strategy"], plan["analysis"]["direction"])]
      row[0] += 1
      row[1] += result.r
      row[4] += result.r if day_of(plan["published_at"]) != SPIKE_DAY else 0.0
  for plan, result in go:
    if result.filled and day_of(plan["created_at"]).month == 9:
      row = per[plan["go_strategy"]]
      row[2] += 1
      row[3] += result.r
      row[5] += result.r if day_of(plan["created_at"]) != SPIKE_DAY else 0.0
  strategies = [[name, v[0], signed(v[1]), v[2], signed(v[3]), signed(v[3] - v[1]), signed(v[5] - v[4])]
                for name, v in sorted(per.items(), key=lambda item: item[1][3] - item[1][1])]
  return "\n".join([
    table(["trading days", "live plans", "live R", "Python filled", "Python win", "Python R", "Go filled", "Go win", "Go R", "Go − Python"], weeks), "",
    "Per strategy, September (simulated R):", "",
    table(["strategy", "Python trades", "Python R", "Go trades", "Go R", "Go − Python", "without 24 Sep"], strategies),
  ])


def week_of(day: dt.date) -> str:
  monday = day - dt.timedelta(days=day.weekday())
  return f"{monday:%d %b}"


def go_books_section(rows: list[dict], books: list[dict], start: dt.date, end: dt.date) -> str:
  live = {r["plan_id"]: r for r in rows if r["lane"] == "go" and start <= day_of(r["closed"]) <= end}
  recorded: dict[str, dict] = {}
  for row in books:
    if not str(row["group_id"]).startswith("v8:go_opp") or not start <= day_of(row["closed_at"]) <= end:
      continue
    item = recorded.setdefault(row["group_id"], {"pips": 0.0, "usd": 0.0, "settled": False, "day": day_of(row["closed_at"]), "symbol": row["symbol"], "rows": 0})
    item["rows"] += 1
    item["pips"] += row["result_pips"] or 0.0
    if row["exit_source"] == "broker_deal":
      item["settled"], item["usd"] = True, item["usd"] + (row["net_usd"] or 0.0)
  out = []
  for label, fx in (("XAU", False), ("FX", True)):
    mine = {k: v for k, v in live.items() if (v["symbol_id"] != XAU) == fx}
    theirs = {k: v for k, v in recorded.items() if (v["symbol"] != "XAU") == fx}
    weeks = sorted({day_of(v["closed"]) - dt.timedelta(days=day_of(v["closed"]).weekday()) for v in mine.values()}
                   | {v["day"] - dt.timedelta(days=v["day"].weekday()) for v in theirs.values()})
    body = []

    def line(name: str, keys_live: list[str], keys_books: list[str]) -> list:
      both = [k for k in keys_live if k in theirs]
      wins = sum(mine[k]["net"] > 0 for k in keys_live)
      return [name, len(keys_live), f"{100 * wins / len(keys_live):.0f}%" if keys_live else "—", signed(sum(mine[k]["pips"] for k in keys_live)),
              signed(sum(mine[k]["net"] for k in keys_live), 0), len(keys_books), signed(sum(theirs[k]["pips"] for k in keys_books)),
              len(both), signed(sum(theirs[k]["pips"] - mine[k]["pips"] for k in both)),
              sum((theirs[k]["pips"] > 0) != (mine[k]["pips"] > 0) for k in both), sum(theirs[k]["settled"] for k in keys_books)]

    for monday in weeks:
      span = (monday, monday + dt.timedelta(days=6))
      body.append(line(f"{monday:%d %b}", [k for k, v in mine.items() if between(day_of(v["closed"]), span)],
                       [k for k, v in theirs.items() if between(v["day"], span)]))
    body.append(line("**total**", list(mine), list(theirs)))
    out += [f"**Go lane, {label}**", "",
            table(["week of", "broker plans", "win", "broker pips", "broker $", "books plans", "books pips", "in both", "books − broker pips (both)",
                   "win/loss disagree", "books settled"], body), ""]
  return "\n".join(out)


def books_measure_section(data: dict, rows: list[dict], books: list[dict], start: dt.date, end: dt.date) -> str:
  """What ``result_pips`` of a winning Go plan equals, and whether the rows ACC1 has settled agree with the broker."""
  moves = defaultdict(list)
  for p in data["positions"]:
    if p["lane"] == "go" and p["symbol_id"] == XAU:
      sign = 1 if p["direction"] == "BUY" else -1
      moves[p["plan_id"]] += [((c["exit"] - c["entry"]) * sign / 0.1, c["volume"]) for c in p["closing"]]
  recorded = defaultdict(float)
  for row in books:
    if start <= day_of(row["closed_at"]) <= end:
      recorded[row["group_id"]] += row["result_pips"] or 0.0
  wins = [(recorded[k], v) for k, v in moves.items() if recorded.get(k, 0) > 0]
  furthest = sum(abs(r - max(m for m, _ in v)) <= 3 for r, v in wins)
  weighted = sum(abs(r - sum(m * q for m, q in v) / sum(q for _, q in v)) <= 3 for r, v in wins)
  broker = {r["plan_id"]: r["net"] for r in rows if r["lane"] == "go"}
  settled = [r for r in books if r["exit_source"] == "broker_deal" and r["group_id"] in broker]
  usd = defaultdict(float)
  for row in settled:
    usd[row["group_id"]] += row["net_usd"] or 0.0
  close = sum(abs(value - broker[k]) <= 0.05 for k, value in usd.items())
  return "\n".join([
    f"- Of {len(wins)} winning XAU Go plans in the books, {furthest} record (±3 pips) the **furthest single close** of the plan and {weighted} the "
    f"volume-weighted result. The books' pips measure how far the best piece ran, not what the position earned.",
    f"- Rows settled from broker deals (ACC1, any date in the export): {len(usd)} plans, {close} agree with the broker's money to $0.05 "
    f"(books {signed(sum(usd.values()), 2)}, broker {signed(sum(broker[k] for k in usd), 2)}).",
  ])


# ---------------------------------------------------------------------------------------------------------------------------------------- main

def selftest() -> None:
  row = {"plan_id": "v8:a", "direction": "BUY", "sent": 100, "opened": 100, "entry": 100.0, "r": 1.0}
  plan = {"plan_id": "v8:b", "published_at": 160, "analysis": {"direction": "BUY"}, "entry": {"legs": [{"price": "100.5"}]}}
  assert match_live([row], [plan]) == {"v8:a": (0, "time and price")}
  assert match_live([row], [plan | {"plan_id": "v8:a", "published_at": 10**9}]) == {"v8:a": (0, "plan id")}
  assert match_live([row], [plan | {"analysis": {"direction": "SELL"}}]) == {}
  good, bad = model.Result(filled=True, r=0.9), model.Result(filled=True, r=-1.0)
  assert score([(row, good)])["passes"] and not score([(row, bad)])["passes"] and score([(row, model.Result())])["same"] == 0
  assert between(dt.date(2026, 9, 18), CALIBRATE) and not between(dt.date(2026, 9, 21), CALIBRATE) and between(dt.date(2026, 9, 21), HOLD_OUT)
  assert week_of(dt.date(2026, 10, 1)) == "28 Sep"
  books = [{"group_id": "v8:go_opp_x", "closed_at": dt.datetime(2026, 9, 29, 12, tzinfo=UTC).timestamp(), "result_pips": 38.0, "net_usd": None,
            "exit_source": None, "symbol": "XAU"}]
  live = [{"lane": "go", "plan_id": "v8:go_opp_x", "symbol_id": XAU, "closed": books[0]["closed_at"], "pips": -50.0, "net": -10.0}]
  text = go_books_section(live, books, dt.date(2026, 9, 29), dt.date(2026, 12, 11))
  assert "| 28 Sep | 1 | 0% | -50.0 | -10 | 1 | +38.0 | 1 | +88.0 | 1 | 0 |" in text
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--deals")
  parser.add_argument("--capture")
  parser.add_argument("--python", action="append", default=[])
  parser.add_argument("--go-plans")
  parser.add_argument("--books")
  parser.add_argument("--out")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not all((args.deals, args.capture, args.python, args.go_plans, args.books, args.out)):
    sys.exit("--deals, --capture, --python, --go-plans, --books and --out are required")

  data = broker_file.load(args.deals)
  print(f"accounts in the deals file: {data['account_id']}; moneyDigits: {data['money_digits']}")
  rows = broker_file.plans(data)
  bars = json.loads(Path(args.capture).read_text(encoding="utf-8"))["timeframes"]["M1"]
  times = [b[0] for b in bars]
  plans, matches, sources = read_python(args.python)
  study.check_names(Counter([p["analysis"]["strategy"] for p in plans] + [m["strategy"] for m in matches]))
  go_plans, _ = study.go_plan_rows(Path(args.go_plans).read_text(encoding="utf-8").splitlines())
  books = json.loads(Path(args.books).read_text(encoding="utf-8"))

  live = [r for r in rows if r["lane"] == "auto" and r["symbol_id"] == XAU and dt.date(2026, 9, 1) <= day_of(r["opened"]) <= dt.date(2026, 9, 30)]
  matched = match_live(live, plans)
  risk_orders = [o for o in data["orders"] if o["client_order_id"].endswith(":RISK") and o["client_order_id"].startswith("v8:") and o["symbol_id"] == XAU]
  own = broker_file.entry_orders(data)
  ratios = sorted(o["volume"] / sum(x["volume"] for x in own[o["client_order_id"].rsplit(":", 1)[0]] if not x["client_order_id"].endswith(":RISK"))
                  for o in risk_orders if between(day_of(o["opened_ms"] / 1000), CALIBRATE)
                  and any(not x["client_order_id"].endswith(":RISK") for x in own[o["client_order_id"].rsplit(":", 1)[0]]))
  base = model.Params(risk_weight=round(ratios[len(ratios) // 2], 3), risk_since=int(min(o["opened_ms"] for o in risk_orders) / 1000) - 60)
  params, tried = calibrate(live, matched, plans, bars, times, base)

  calibration, _ = calibration_section(live, matched, plans, matches, bars, times, params, tried, base)
  python_run = [(p, run(p, bars, times, params)) for p in plans]
  weekend = sum(dt.datetime.fromtimestamp(go_at(p), UTC).weekday() >= 5 for p in go_plans)
  go_run = [(p, run(p, bars, times, params, go_at(p))) for p in go_plans if dt.datetime.fromtimestamp(go_at(p), UTC).weekday() < 5]
  body = [
    "# PAR1c: the broker's deals, one calibrated execution model, Python against Go", "",
    inputs_section(args, data), "",
    "## 1. 17 September", "", anomaly_section(data), "",
    "## 2. What the account did (broker deals), by lane", "",
    "A plan is all its legs (for /algo, one signal), dated by its last close; the trading day ends 21:00 UTC. R needs the plan's stop, which only the v8 "
    "orders carry.", "",
    "### Auto XAU", "", lane_rows(rows, "auto", False), "", "### Auto FX", "", lane_rows(rows, "auto", True), "",
    "### /algo (manual signals, XAU)", "", lane_rows(rows, "algo", False), "",
    "## 3. Calibrating the execution model", "", calibration, "",
    "## 4. Where the misses come from", "", exits_section(data, live, matched, plans, bars, times, params), "",
    "## 5. Replay coverage of the live plans", "", coverage_section(live, matched, plans, matches, sources), "",
    "## 6. Python against Go on the same bars, same model, 1–30 September", "",
    "Live is what the broker did with the plans the September bot really sent; Python is the replay of commit 7a66207; Go is current master's plan path.",
    f"The Python replay runs week by week from Monday 00:00 UTC, so Go plans published on a Saturday or Sunday ({weekend}) are left out of both tables.", "",
    compare_section(python_run, go_run, live), "",
    "## 7. The Go lane in production, 29 September – 11 December: broker against books", "",
    "Books are `auto_trade_results.result_pips` (and `net_usd` where `exit_source='broker_deal'`); a plan is matched by its plan id.", "",
    go_books_section(rows, books, dt.date(2026, 9, 29), dt.date(2026, 12, 11)), "",
    books_measure_section(data, rows, books, dt.date(2026, 9, 29), dt.date(2026, 12, 11)), "",
  ]
  out = Path(args.out)
  out.mkdir(parents=True, exist_ok=True)
  (out / "par1c.md").write_text("\n".join(body), encoding="utf-8")
  print(f"wrote {out / 'par1c.md'}")


if __name__ == "__main__":
  main()
