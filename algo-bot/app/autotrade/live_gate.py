"""GATE1: risk follows each strategy's settled expectancy. Nothing is switched off.

Owner rule, 16 Dec 2026: no symbol, strategy or lane stops trading. A strategy whose settled results are negative keeps trading at a lower risk while it is diagnosed
and fixed, and returns to full risk when its own settled results recover. Only the size of a plan moves: stop, entry, targets and ladder are the plan builder's, unchanged.

Two multipliers, multiplied together, are applied to Auto Algo plans (``trade_plan_builder`` and the swing lane; manual ``/algo`` and manual trades never come here):

* **Tier** per strategy x symbol (``execution.live_risk_tiers``). The rows that count are ``auto_trade_results`` of the ``algo_auto`` stream booked from the broker's
  deal (``exit_source = 'broker_deal'``): estimated rows and ``unattributed:*`` positions do not. The strategy is the catalog id of the plan's opportunity
  (``auto_trade_plan_snapshots.opportunity_id`` -> ``analysis_opportunities.strategy``); a row with no snapshot cannot be attributed and is not counted.
    - ``new``       fewer than ``min_trades`` settled trades of the current version: full risk.
    - ``full``      mean ``net_r`` of the last ``window_trades`` is at least ``min_expectancy_r``: full risk.
    - ``probation`` mean below ``min_expectancy_r``: ``probation_multiplier`` of the risk.
  Recovery: ``recover_trades`` settled trades after the strategy entered probation whose own mean ``net_r`` is not negative. The expectancy window then restarts at
  the first of those trades (they count), so the old losses cannot send the strategy straight back: that is what stops the flapping at the boundary. Evaluating
  the rows in order from the database makes the tier a pure function of the history: a lost Redis key or a restart changes nothing.
  Version: a strategy's version is ``analysis.strategies.<id>.version``. The database does not store it per trade, so the gate keeps a history of the versions it has
  seen (Redis, ``auto_trade:gate:versions:<id>``): the first time it sees a strategy, every settled row belongs to the version live now; when the configured version
  changes, the new version starts at that moment, and a row belongs to the version live at its close time. A new version therefore starts at ``new``.
* **Day brake** (``execution.day_brake``): once the realized ``net_r`` of ``algo_auto`` since the latest 21:00 UTC roll is at or below ``r``, every new Auto plan of
  the rest of that trading day is sized at ``multiplier`` on top of its tier. Realized means settled rows and, until they settle, the estimated ones (the brake must
  act on the day). The brake is latched in Redis until the next roll: a later settlement that lifts the day above ``r`` does not release it before the roll.

Volume: ``risk_percent`` (risk-sized plans) or ``risk_multiplier`` (owner-equity-table plans) is scaled, the executor sizes from those. It cannot size below the broker
minimum lot (it refuses the plan), so a scaled size below 0.01 lot is raised to exactly the minimum and the effective risk is recorded on the plan and logged.

LOT1: an instrument may declare ``execution.auto_sizing.min_lots_after_multipliers`` (XAU: 0.04, one broker minimum for each of four targets). A risk-sized plan's ladder
is then ``min(max(scaled lots, the floor), full-size lots)``: the multipliers reduce the size but not below a volume the executor can split across the targets, and the
floor never takes a plan above its full size.
"""
from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any, Awaitable, Callable, Iterable, Sequence

from app.autotrade.recon import DAY, ROLL_GRACE_SECONDS, last_roll

log = logging.getLogger(__name__)

MODE_OFF = "off"
MODE_ENFORCE = "enforce"
NEW, FULL, PROBATION = "new", "full", "probation"
MIN_LOT = Decimal("0.01")
# The settled history needed to judge: more than any window.
HISTORY_LIMIT = 400
TIER_KEY_PREFIX = "auto_trade:gate"
INDEX_KEY = f"{TIER_KEY_PREFIX}:index"
BRAKE_KEY_PREFIX = "auto_trade:day_brake"
VERSIONS_KEY_PREFIX = f"{TIER_KEY_PREFIX}:versions"


class GateConfigError(ValueError):
  pass


@dataclass(frozen=True)
class TierSettings:
  mode: str = MODE_ENFORCE
  window_trades: int = 30
  min_trades: int = 15
  min_expectancy_r: float = 0.0
  probation_multiplier: float = 0.25
  recover_trades: int = 10
  # The statistical trigger (docs/risk-tiers.md): with at least ``confidence_min_trades`` settled trades in the window, probation as soon as the probability that the strategy's true
  # mean ``net_r`` is below ``min_expectancy_r`` reaches ``confidence`` (normal posterior, prior N(0, prior_sd_r^2)). It only ever adds an earlier way in, never removes the
  # ``min_trades`` rule above. ``confidence`` 1.0 switches it off.
  confidence: float = 0.90
  confidence_min_trades: int = 8
  prior_sd_r: float = 0.5
  # Owner list (16 Dec 2026): catalog ids that start on probation whatever their settled history says, and leave it the way any strategy does (``recover_trades`` settled
  # trades whose own mean ``net_r`` is not negative) or when the owner removes them from the list.
  probation_strategies: tuple[str, ...] = ()

  @property
  def enforced(self) -> bool:
    return self.mode == MODE_ENFORCE


@dataclass(frozen=True)
class BrakeSettings:
  mode: str = MODE_ENFORCE
  r: float = -2.0
  multiplier: float = 0.5

  @property
  def enforced(self) -> bool:
    return self.mode == MODE_ENFORCE


def _section(section: Any, name: str, keys: tuple[str, ...]) -> dict:
  if section is None:
    return {}
  if hasattr(section, "to_dict"):
    section = section.to_dict()
  elif not isinstance(section, dict):
    section = {key: getattr(section, key) for key in keys if hasattr(section, key)}
  unknown = sorted(set(section) - set(keys))
  if unknown:
    raise GateConfigError(f"{name} has unknown keys {unknown}")
  return dict(section)


def _number(name: str, value: Any) -> float:
  if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
    raise GateConfigError(f"{name} must be a number, got {value!r}")
  return float(value)


def _count(name: str, value: Any) -> int:
  if isinstance(value, bool) or not isinstance(value, int):
    raise GateConfigError(f"{name} must be a whole number, got {value!r}")
  return value


def _mode(name: str, value: Any) -> str:
  if value not in (MODE_OFF, MODE_ENFORCE):
    raise GateConfigError(f"{name}.mode must be 'off' or 'enforce', got {value!r}")
  return str(value)


def _multiplier(name: str, value: Any) -> float:
  number = _number(name, value)
  if not 0 < number <= 1:
    raise GateConfigError(f"{name} must be in (0, 1], got {value!r}")
  return number


def parse_tiers(section: Any) -> TierSettings:
  keys = ("mode", "window_trades", "min_trades", "min_expectancy_r", "probation_multiplier", "recover_trades", "probation_strategies", "confidence", "confidence_min_trades", "prior_sd_r")
  values = _section(section, "live_risk_tiers", keys)
  defaults = TierSettings()
  window = _count("live_risk_tiers.window_trades", values.get("window_trades", defaults.window_trades))
  minimum = _count("live_risk_tiers.min_trades", values.get("min_trades", defaults.min_trades))
  recover = _count("live_risk_tiers.recover_trades", values.get("recover_trades", defaults.recover_trades))
  if not window >= minimum >= 5:
    raise GateConfigError(f"live_risk_tiers needs window_trades >= min_trades >= 5, got {window} and {minimum}")
  if not 1 <= recover <= window:
    raise GateConfigError(f"live_risk_tiers.recover_trades must be between 1 and window_trades, got {recover}")
  confidence = _number("live_risk_tiers.confidence", values.get("confidence", defaults.confidence))
  if not 0.5 < confidence <= 1.0:
    raise GateConfigError(f"live_risk_tiers.confidence must be in (0.5, 1], got {confidence}")
  confidence_min = _count("live_risk_tiers.confidence_min_trades", values.get("confidence_min_trades", min(defaults.confidence_min_trades, window)))
  if not 5 <= confidence_min <= window:
    raise GateConfigError(f"live_risk_tiers.confidence_min_trades must be between 5 and window_trades, got {confidence_min}")
  prior_sd = _number("live_risk_tiers.prior_sd_r", values.get("prior_sd_r", defaults.prior_sd_r))
  if not prior_sd > 0:
    raise GateConfigError(f"live_risk_tiers.prior_sd_r must be above 0, got {prior_sd}")
  listed = values.get("probation_strategies", ())
  if not isinstance(listed, (list, tuple)) or any(not isinstance(item, str) or not item for item in listed) or len(set(listed)) != len(listed):
    raise GateConfigError(f"live_risk_tiers.probation_strategies must be a list of distinct strategy ids, got {listed!r}")
  from app.analysis_client.provenance import CATALOG_STRATEGY_IDS

  unknown = sorted(set(listed) - set(CATALOG_STRATEGY_IDS))
  if unknown:
    raise GateConfigError(f"live_risk_tiers.probation_strategies names strategies that are not in the catalog: {unknown}")
  return TierSettings(
    probation_strategies=tuple(listed),
    mode=_mode("live_risk_tiers", values.get("mode", defaults.mode)),
    window_trades=window,
    min_trades=minimum,
    min_expectancy_r=_number("live_risk_tiers.min_expectancy_r", values.get("min_expectancy_r", defaults.min_expectancy_r)),
    probation_multiplier=_multiplier("live_risk_tiers.probation_multiplier", values.get("probation_multiplier", defaults.probation_multiplier)),
    recover_trades=recover,
    confidence=confidence,
    confidence_min_trades=confidence_min,
    prior_sd_r=prior_sd,
  )


def parse_brake(section: Any) -> BrakeSettings:
  values = _section(section, "day_brake", ("mode", "r", "multiplier"))
  defaults = BrakeSettings()
  r = _number("day_brake.r", values.get("r", defaults.r))
  if not r < 0:
    raise GateConfigError(f"day_brake.r must be below 0, got {r}")
  return BrakeSettings(
    mode=_mode("day_brake", values.get("mode", defaults.mode)),
    r=r,
    multiplier=_multiplier("day_brake.multiplier", values.get("multiplier", defaults.multiplier)),
  )


def _config():
  from app.core.config import runtime_config

  return runtime_config


def tier_settings() -> TierSettings:
  return parse_tiers(getattr(_config(), "live_risk_tiers", None))


def brake_settings() -> BrakeSettings:
  return parse_brake(getattr(_config(), "day_brake", None))


# ------------------------------------------------------------------------------------------------------------------------------------ the tier

@dataclass(frozen=True)
class Tier:
  tier: str
  multiplier: float
  n: int  # settled trades in the window the verdict rests on
  expectancy_r: float | None
  win_rate: float | None
  net_r: float
  since: int | None  # close time of the trade at which the strategy entered probation
  p_below: float | None = None  # P(true mean net_r < min_expectancy_r) of the window, None below confidence_min_trades

  def to_dict(self) -> dict:
    return {
      "tier": self.tier, "multiplier": self.multiplier, "n": self.n, "expectancy_r": self.expectancy_r, "win_rate": self.win_rate,
      "net_r": round(self.net_r, 3), "since": self.since, "p_below": None if self.p_below is None else round(self.p_below, 3),
    }


SD_FLOOR_R = 0.1  # a run of identical results has sd 0: never treat it as infinite certainty


def p_mean_below(window: Sequence[float], threshold: float, prior_sd: float) -> float | None:
  """P(true mean < threshold) for the R results of a window: the mean has a normal posterior with precision 1/prior_sd^2 + n/s^2 and mean (n m / s^2) / precision (prior N(0, prior_sd^2), s the
  sample standard deviation floored at SD_FLOOR_R). None with fewer than two results."""
  n = len(window)
  if n < 2:
    return None
  m = sum(window) / n
  s = max(math.sqrt(sum((x - m) ** 2 for x in window) / (n - 1)), SD_FLOOR_R)
  precision = 1 / prior_sd**2 + n / s**2
  posterior_mean = (n * m / s**2) / precision
  return 0.5 * math.erfc(-(threshold - posterior_mean) * math.sqrt(precision) / math.sqrt(2))


def evaluate(trades: Sequence[tuple[int, float]], config: TierSettings, *, forced: bool = False) -> Tier:
  """The tier of one strategy x symbol from its settled trades of the current version, oldest first as ``(closed_at, net_r)``. A pure function of the history.

  ``forced`` (the strategy is on the owner's ``probation_strategies`` list) starts it on probation before its first trade; the recovery rule is the usual one.
  """
  results = [float(r) for _, r in trades]
  epoch = 0  # the expectancy window starts here (restarted by a recovery)
  probation_from: int | None = 0 if forced else None
  entered_at: int | None = None
  ever_probation = forced
  for i in range(len(results)):
    if probation_from is None:
      window = results[max(epoch, i + 1 - config.window_trades): i + 1]
      by_mean = len(window) >= config.min_trades and sum(window) / len(window) < config.min_expectancy_r
      by_confidence = False
      if config.confidence < 1.0 and len(window) >= config.confidence_min_trades:
        p = p_mean_below(window, config.min_expectancy_r, config.prior_sd_r)
        by_confidence = p is not None and p >= config.confidence
      if by_mean or by_confidence:
        probation_from, entered_at, ever_probation = i + 1, int(trades[i][0]), True
    else:
      after = results[probation_from: i + 1]
      if len(after) >= config.recover_trades and sum(after[-config.recover_trades:]) / config.recover_trades >= 0:
        epoch = i + 1 - config.recover_trades
        probation_from, entered_at = None, None
  window = results[max(epoch, len(results) - config.window_trades):]
  expectancy = sum(window) / len(window) if window else None
  win_rate = 100.0 * sum(r > 0 for r in window) / len(window) if window else None
  if probation_from is not None:
    tier, multiplier = PROBATION, config.probation_multiplier
  elif not ever_probation and len(results) < config.min_trades:
    tier, multiplier = NEW, 1.0
  else:
    tier, multiplier = FULL, 1.0
  p_below = p_mean_below(window, config.min_expectancy_r, config.prior_sd_r) if len(window) >= config.confidence_min_trades else None
  return Tier(tier, multiplier, len(window), None if expectancy is None else round(expectancy, 4),
              None if win_rate is None else round(win_rate, 1), sum(window), entered_at, p_below)


def configured_version(strategy_id: str) -> str:
  strategies = getattr(getattr(_config(), "analysis", None), "strategies", None)
  node = getattr(strategies, strategy_id, None) if strategies is not None else None
  version = getattr(node, "version", None)
  return str(version) if version else "unversioned"


async def version_start(client: Any, strategy_id: str, *, version: str, now: float) -> int:
  """The moment the current version of a strategy went live, as far as the gate has seen: 0 the first time (the whole history is of this version)."""
  key = f"{VERSIONS_KEY_PREFIX}:{strategy_id}"
  raw = await client.get(key)
  history = json.loads(raw) if raw else []
  if not history or history[-1]["version"] != version:
    history.append({"version": version, "since": 0 if not history else int(now)})
    await client.set(key, json.dumps(history))
  return int(history[-1]["since"])


SETTLED_SQL = (
  "SELECT r.group_id, r.symbol, r.closed_at, r.net_r, COALESCE(o.strategy, '') AS strategy_id "
  "FROM auto_trade_results r "
  "LEFT JOIN auto_trade_plan_snapshots s ON s.plan_id = r.group_id "
  "LEFT JOIN analysis_opportunities o ON o.opportunity_id = s.opportunity_id "
  "WHERE r.trade_stream = 'algo_auto' AND r.exit_source = 'broker_deal' AND r.net_r IS NOT NULL AND r.group_id NOT LIKE 'unattributed:%' "
  "ORDER BY r.closed_at, r.group_id"
)
DAY_SQL = (
  "SELECT COALESCE(SUM(COALESCE(net_r, realized_pips / NULLIF(weighted_risk_pips, 0), result_pips / NULLIF(stop_pips, 0))), 0) AS r, "
  "COUNT(*) AS n, COALESCE(SUM(net_usd), 0) AS usd FROM auto_trade_results "
  "WHERE trade_stream = 'algo_auto' AND closed_at > $1 AND group_id NOT LIKE 'unattributed:%'"
)

Loader = Callable[[], Awaitable[list[dict]]]


async def _load_settled() -> list[dict]:
  from app.persistence import store

  async with store._connect() as db:
    return [dict(row) for row in await db.fetch(SETTLED_SQL)]


def group_rows(rows: Iterable[dict]) -> dict[tuple[str, str], list[dict]]:
  grouped: dict[tuple[str, str], list[dict]] = {}
  for row in rows:
    strategy = str(row.get("strategy_id") or "")
    if not strategy or str(row.get("group_id") or "").startswith("unattributed:"):
      continue  # no snapshot: the strategy cannot be named, so the row cannot be judged
    grouped.setdefault((str(row["symbol"]).upper(), strategy), []).append(row)
  return grouped


def _state_key(symbol: str, strategy: str) -> str:
  return f"{TIER_KEY_PREFIX}:{symbol.upper()}:{strategy}"


async def recompute(client: Any, *, loader: Loader | None = None, now: float | None = None) -> list[dict]:
  """Recompute every strategy x symbol from the settled history, store the state, and return the tier changes ``[{symbol, strategy, old, new, ...}]``."""
  now = time.time() if now is None else now
  config = tier_settings()
  rows = await (loader or _load_settled)()
  changes = []
  for (symbol, strategy), items in sorted(group_rows(rows).items()):
    version = configured_version(strategy)
    started = await version_start(client, strategy, version=version, now=now)
    trades = [(int(r["closed_at"]), float(r["net_r"])) for r in items if int(r["closed_at"]) >= started][-HISTORY_LIMIT:]
    forced = strategy in config.probation_strategies
    tier = evaluate(trades, config, forced=forced)
    key = _state_key(symbol, strategy)
    previous_raw = await client.get(key)
    previous = json.loads(previous_raw) if previous_raw else None
    state = {**tier.to_dict(), "version": version, "symbol": symbol, "strategy": strategy, "updated_at": int(now), "owner_list": forced}
    await client.set(key, json.dumps(state))
    await client.sadd(INDEX_KEY, f"{symbol}|{strategy}")
    await client.hset(f"auto_trade:metrics:{symbol}:strategy_tier", f"strategy={strategy}", 1 if tier.tier == PROBATION else 0)
    old = None if previous is None else previous.get("tier")
    if old != tier.tier and not (old is None and tier.tier in (NEW, FULL)):
      changes.append({"symbol": symbol, "strategy": strategy, "old": old or NEW, "new": tier.tier, **state})
  return changes


async def read_states(client: Any) -> list[dict]:
  states = []
  for member in sorted(await client.smembers(INDEX_KEY) or ()):
    text = member.decode() if isinstance(member, bytes) else str(member)
    symbol, _, strategy = text.partition("|")
    raw = await client.get(_state_key(symbol, strategy))
    if raw:
      states.append(json.loads(raw))
  return states


# ------------------------------------------------------------------------------------------------------------------------------------- the day

async def day_realized(*, now: float, loader: Callable[[int], Awaitable[dict]] | None = None) -> dict:
  start = last_roll(now)
  if loader is not None:
    row = await loader(start)
  else:
    from app.persistence import store

    async with store._connect() as db:
      row = dict(await db.fetchrow(DAY_SQL, start))
  return {"roll": start, "r": round(float(row["r"]), 3), "trades": int(row["n"]), "usd": round(float(row["usd"]), 2)}


async def brake_state(client: Any, *, now: float, config: BrakeSettings | None = None, loader: Callable[[int], Awaitable[dict]] | None = None) -> dict:
  """``{engaged, r, trades, usd, newly}``. The brake latches at the first look that finds the day at or below ``r`` and holds until the next roll."""
  config = config or brake_settings()
  if not config.enforced:
    return {"engaged": False, "r": None, "trades": 0, "usd": 0.0, "newly": False, "roll": last_roll(now)}
  roll = last_roll(now)
  key = f"{BRAKE_KEY_PREFIX}:{roll}"
  latched = await client.get(key)
  if latched:
    held = json.loads(latched)
    return {"engaged": True, "newly": False, "roll": roll, **{k: held[k] for k in ("r", "trades", "usd")}}
  day = await day_realized(now=now, loader=loader)
  if day["r"] <= config.r:
    won = await client.set(key, json.dumps({"r": day["r"], "trades": day["trades"], "usd": day["usd"], "at": int(now)}), nx=True, ex=2 * DAY)
    return {"engaged": True, "newly": bool(won), **day}
  return {"engaged": False, "newly": False, **day}


# ------------------------------------------------------------------------------------------------------------------------------------ the plan

@dataclass(frozen=True)
class RiskDecision:
  multiplier: Decimal
  tier: str
  tier_multiplier: float
  brake: bool
  strategy: str
  version: str | None = None
  n: int | None = None
  expectancy_r: float | None = None

  def tags(self) -> tuple[str, ...]:
    tags = [f"risk_tier:{self.tier}", f"risk_multiplier:{self.multiplier.normalize():f}"]
    if self.brake:
      tags.append("day_brake:engaged")
    return tuple(tags)

  def label(self) -> str | None:
    """The line of the trade card; none when the plan is at full size."""
    if self.multiplier == 1:
      return None
    parts = [self.tier] + (["day brake"] if self.brake else [])
    return f"{' + '.join(parts)} ×{self.multiplier.normalize():f}"


FULL_SIZE = RiskDecision(Decimal("1"), "off", 1.0, False, "")


def strategy_id_of(match: Any) -> str:
  """The catalog id of the plan's strategy: the ``catalog:<id>`` tag the Go adapter stamps, else the lower-cased strategy name."""
  for tag in getattr(match, "tags", ()) or ():
    if str(tag).startswith("catalog:"):
      return str(tag)[len("catalog:"):]
  return str(getattr(match, "strategy", "") or "").strip().lower().replace(" ", "_")


async def decide(client: Any, symbol: str, strategy_id: str, *, now: float | None = None, send: Callable[[str], Awaitable[None]] | None = None,
                 loader: Callable[[int], Awaitable[dict]] | None = None) -> RiskDecision:
  """The size multiplier of one new Auto plan. Never raises: what cannot be established leaves the plan at full size, which is today's behaviour."""
  now = time.time() if now is None else now
  tiers, brake = tier_settings(), brake_settings()
  tier_name, tier_multiplier, n, expectancy, version = FULL if tiers.enforced else "off", 1.0, None, None, None
  if tiers.enforced:
    try:
      raw = await client.get(_state_key(symbol, strategy_id))
      if raw:
        state = json.loads(raw)
        tier_name, n, expectancy, version = state["tier"], state.get("n"), state.get("expectancy_r"), state.get("version")
        tier_multiplier = tiers.probation_multiplier if tier_name == PROBATION else 1.0
      else:
        # no settled trade yet: a strategy on the owner's list is on probation from its first plan, any other starts new
        tier_name = PROBATION if strategy_id in tiers.probation_strategies else NEW
        tier_multiplier = tiers.probation_multiplier if tier_name == PROBATION else 1.0
    except Exception:  # noqa: BLE001
      log.exception("live gate tier unavailable symbol=%s strategy=%s: full size", symbol, strategy_id)
      tier_name = NEW
  braked = False
  try:
    state = await brake_state(client, now=now, config=brake, loader=loader)
    braked = bool(state["engaged"])
    if state["newly"]:
      await client.hincrby(f"auto_trade:metrics:{symbol.upper()}", "day_brake_engaged", 1)
      await (send or _send_owner)(brake_card(state, brake))
  except Exception:  # noqa: BLE001
    log.exception("live gate day brake unavailable: not applied")
  multiplier = Decimal(str(tier_multiplier)) * (Decimal(str(brake.multiplier)) if braked else Decimal("1"))
  return RiskDecision(multiplier, tier_name, tier_multiplier, braked, strategy_id, version, n, expectancy)


async def count_plan(client: Any, symbol: str, decision: RiskDecision) -> None:
  from app.autotrade.lifecycle import increment_metric

  await increment_metric(client, "plan_risk_tier", symbol=symbol, dimensions={"tier": decision.tier, "strategy": decision.strategy, "symbol": symbol.upper()})


# --------------------------------------------------------------------------------------------------------------------------- scaling the size

def min_lots_after_multipliers(cfg: Any) -> Decimal | None:
  """LOT1: the effective instrument's ``execution.auto_sizing.min_lots_after_multipliers``, or None when it declares none."""
  section = getattr(getattr(cfg, "execution", None), "auto_sizing", None)
  values = _section(section, "execution.auto_sizing", ("min_lots_after_multipliers",))
  value = values.get("min_lots_after_multipliers")
  if value is None:
    return None
  _number("execution.auto_sizing.min_lots_after_multipliers", value)
  lots = Decimal(str(value))
  if lots < MIN_LOT or lots % MIN_LOT:
    raise GateConfigError(f"execution.auto_sizing.min_lots_after_multipliers must be a whole number of {MIN_LOT} lots, got {value!r}")
  return lots


@dataclass(frozen=True)
class LotFloor:
  """The ladder lots of one risk-sized plan under the floor. ``risk_percent`` is None when the scaled percent already buys ``floored_lots``."""

  base_lots: Decimal
  floored_lots: Decimal
  risk_percent: Decimal | None


def _lots_of(percent: Decimal, *, equity: float, stop_pips: float, pip_value_per_lot: float) -> Decimal:
  """Lots the executor buys with ``percent`` of equity: budget / (stop pips x pip value), floored to the broker step."""
  raw = Decimal(str(equity)) * percent / 100 / (Decimal(str(round(stop_pips, 6))) * Decimal(str(pip_value_per_lot)))
  return raw.quantize(MIN_LOT, rounding=ROUND_FLOOR)


def floor_lots(
  *, scaled_percent: Decimal, base_percent: Decimal, floor: Decimal, equity: float, stop_pips: float, pip_value_per_lot: float,
) -> LotFloor:
  """``min(max(scaled lots, floor), base lots)``, with the risk percent that makes the executor buy exactly that."""
  base_percent, _ = floor_percent_to_min_lot(base_percent, equity=equity, stop_pips=stop_pips, pip_value_per_lot=pip_value_per_lot)
  size = {"equity": equity, "stop_pips": stop_pips, "pip_value_per_lot": pip_value_per_lot}
  base_lots = max(MIN_LOT, _lots_of(base_percent, **size))
  scaled_lots = max(MIN_LOT, _lots_of(scaled_percent, **size))
  lots = min(max(scaled_lots, floor), base_lots)
  if lots <= scaled_lots:
    return LotFloor(base_lots, lots, None)
  if lots == base_lots:
    return LotFloor(base_lots, lots, base_percent)
  # Half a step above the lots wanted: the executor sizes from its own equity reading, which may sit a little below this one.
  buy = (lots + MIN_LOT / 2) * Decimal(str(round(stop_pips, 6))) * Decimal(str(pip_value_per_lot)) * 100 / Decimal(str(equity))
  return LotFloor(base_lots, lots, _round_up(buy, 4))

def _round_up(value: Decimal, places: int) -> Decimal:
  return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_CEILING)


def scale_leg_lots(lots: Decimal, scale: Decimal) -> Decimal:
  """The XAU risk leg scales with the plan; it cannot go below the minimum lot."""
  return max(MIN_LOT, (Decimal(lots) * scale).quantize(MIN_LOT, rounding=ROUND_HALF_UP))


def floor_percent_to_min_lot(percent: Decimal, *, equity: float | None, stop_pips: float, pip_value_per_lot: float | None) -> tuple[Decimal, bool]:
  """``percent`` of equity, raised to the smallest percent that buys the minimum lot. The executor floors lots to the broker step and refuses a plan below it."""
  if not equity or equity <= 0 or not stop_pips or stop_pips <= 0 or not pip_value_per_lot or pip_value_per_lot <= 0:
    return percent, False
  lots = Decimal(str(equity)) * percent / 100 / (Decimal(str(stop_pips)) * Decimal(str(pip_value_per_lot)))
  if lots >= MIN_LOT:
    return percent, False
  needed = MIN_LOT * Decimal(str(stop_pips)) * Decimal(str(pip_value_per_lot)) * 100 / Decimal(str(equity))
  return _round_up(needed, 4), True


def scale_multiplier(base: Decimal, scale: Decimal, *, symbol: str, equity: float | None) -> tuple[Decimal, bool]:
  """The owner-equity-table plan's ``risk_multiplier`` times ``scale``, raised just enough that table lots x multiplier still rounds to the minimum lot."""
  scaled = base * scale
  if scale == 1 or not equity:
    return scaled, False
  from app.autotrade.group_exposure import planned_lots

  table = planned_lots(symbol=symbol, equity=equity, sizing_mode="equity_table", risk_multiplier=1.0, risk_percent=0.0, stop_pips=0.0, pip_value_per_lot=0.0)
  if not table or table <= 0:
    return scaled, False
  lots = planned_lots(symbol=symbol, equity=equity, sizing_mode="equity_table", risk_multiplier=float(scaled), risk_percent=0.0, stop_pips=0.0, pip_value_per_lot=0.0)
  if lots is not None and lots >= float(MIN_LOT):
    return scaled, False
  return max(scaled, _round_up(Decimal("0.005") / Decimal(str(table)), 4)), True


# ---------------------------------------------------------------------------------------------------------------------------------- telegram

def _pct(value: float | None) -> str:
  return "n/a" if value is None else f"{value:.0f}%"


def _r(value: float | None) -> str:
  return "n/a" if value is None else f"{value:+.2f}R"


def tier_line(state: dict) -> str:
  return (f"{state['symbol']} {state['strategy']}: {state['tier']} ×{state['multiplier']:g} · n {state['n']} · "
          f"expectancy {_r(state.get('expectancy_r'))}")


def change_card(change: dict) -> str:
  return (f"⚖️ <b>Risk tier {change['symbol']} {change['strategy']}</b>: {change['old']} → <b>{change['new']}</b>\n"
          f"n {change['n']} · win rate {_pct(change.get('win_rate'))} · expectancy {_r(change.get('expectancy_r'))} · net {_r(change.get('net_r'))}\n"
          f"Risk ×{change['multiplier']:g}")


def brake_card(state: dict, config: BrakeSettings) -> str:
  return (f"🛑 <b>Day risk brake</b>: the day is at {_r(state['r'])} ({state['trades']} trades, ${state['usd']:+,.2f}).\n"
          f"New Auto plans are sized ×{config.multiplier:g} until the 21:00 UTC roll; trading continues.")


def tier_table(states: Sequence[dict]) -> list[str]:
  return [tier_line(s) for s in sorted(states, key=lambda s: (s["tier"] != PROBATION, s["symbol"], s["strategy"]))]


def startup_card(states: Sequence[dict]) -> str:
  return "⚖️ <b>Risk tiers from settled history</b>\n" + ("\n".join(tier_table(states)) if states else "no settled attributed trades yet: every strategy is new (full size)")


async def recon_lines(client: Any, *, now: float | None = None, loader: Callable[[int], Awaitable[dict]] | None = None, settled: Loader | None = None, geometry: Loader | None = None) -> list[str]:
  """The tier table, the day's realized R and the brake state, for the ``/recon`` card."""
  now = time.time() if now is None else now
  lines = ["", "<b>Risk tiers</b>"]
  states = await read_states(client)
  lines += tier_table(states) or ["no settled attributed trades yet: every strategy is new (full size)"]
  listed = tier_settings().probation_strategies
  if listed:
    lines.append(f"Owner probation list (x{tier_settings().probation_multiplier:g} until 10 settled trades with a non-negative mean): {', '.join(listed)}")
  brake = brake_settings()
  try:
    day = await day_realized(now=now, loader=loader)
    latched = await client.get(f"{BRAKE_KEY_PREFIX}:{last_roll(now)}")
    state = "engaged" if latched else ("armed" if brake.enforced else "off")
    lines.append(f"Day {_r(day['r'])} · {day['trades']} trades · brake {state} (at {_r(brake.r)} → ×{brake.multiplier:g})")
  except Exception:  # noqa: BLE001
    log.exception("live gate day line unavailable")
  try:
    from app.autotrade import confirmed_entry

    if confirmed_entry.settings_of(_config()):
      lines += await confirmed_entry.guard_lines(client, _config(), await (settled or _load_settled)(), now=now)
  except Exception:  # noqa: BLE001
    log.exception("confirmed entry guard unavailable")
  try:
    from app.autotrade import geometry_guard

    if geometry_guard.baseline_of(_config()):
      lines += geometry_guard.guard_lines(_config(), await (geometry or geometry_guard.load_rows)(), now=now)
  except Exception:  # noqa: BLE001
    log.exception("geometry guard unavailable")
  try:
    from app.autotrade import selection_guard

    if selection_guard.rules_of(_config()):
      lines += await selection_guard.guard_lines(client, _config(), await (settled or _load_settled)(), now=now, notify=_send_owner)
  except Exception:  # noqa: BLE001
    log.exception("selection guard unavailable")
  return lines


async def _send_owner(text: str) -> None:
  from app.autotrade.recon import _send_owner as send

  await send(text)


async def refresh(client: Any, *, send: Callable[[str], Awaitable[None]] | None = None, loader: Loader | None = None, now: float | None = None,
                  day_loader: Callable[[int], Awaitable[dict]] | None = None) -> list[dict]:
  """After a settlement, at the roll and at startup: recompute the tiers, tell the owner what changed, and look at the day."""
  now = time.time() if now is None else now
  changes: list[dict] = []
  if tier_settings().enforced:
    changes = await recompute(client, loader=loader, now=now)
    for change in changes:
      await (send or _send_owner)(change_card(change))
  try:
    config = brake_settings()
    state = await brake_state(client, now=now, config=config, loader=day_loader)
    if state["newly"]:
      await client.hincrby("auto_trade:metrics:XAU", "day_brake_engaged", 1)
      await (send or _send_owner)(brake_card(state, config))
  except Exception:  # noqa: BLE001
    log.exception("live gate day brake check failed")
  return changes


async def live_gate_loop() -> None:
  """Startup report, then a recompute at every 21:00 UTC roll (the brake resets by itself: its latch is keyed by the roll)."""
  import asyncio

  from app.persistence import redis_state

  client = redis_state.get_client()
  try:
    await refresh(client)
    if tier_settings().enforced:
      await _send_owner(startup_card(await read_states(client)))
  except asyncio.CancelledError:
    raise
  except Exception:
    log.exception("live gate startup failed")
  while True:
    now = time.time()
    due = last_roll(now) + DAY + ROLL_GRACE_SECONDS
    await asyncio.sleep(max(1.0, due - now))
    try:
      await refresh(client)
    except asyncio.CancelledError:
      raise
    except Exception:
      log.exception("live gate roll failed")


async def on_settlement(client: Any) -> None:
  """Called after a close or a settlement was booked: best effort, never raises into the event loop."""
  try:
    await refresh(client)
  except Exception:  # noqa: BLE001
    log.exception("live gate refresh failed")
