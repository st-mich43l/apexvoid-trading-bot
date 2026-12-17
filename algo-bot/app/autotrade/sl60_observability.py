"""PR-SL60 measurement of the fixed-stop entry: how long a plan waits, which plans lapse unfilled, and any fill that arrives after its window.

Evidence only: nothing here refuses, cancels or sizes anything, and every coroutine catches its own failure (an observability fault must never stop event ingestion).

* ``entry_wait_seconds`` - publish to the first fill of a standard XAU plan. Written to the ``entry_wait_seconds`` metric hash as a count and a sum per strategy and logged, so
  the median and the tail come from the log and the mean from the counters.
* ``entry_expired_unfilled{strategy,case}`` - a standard XAU plan whose every leg lapsed with nothing filled (the executor's ``plan_expired``); ``case`` is the SL60 geometry
  (``a`` Go's zone kept, the stop moved out; ``b`` entry recalculated beyond the zone) remembered at publication.
* ``late_fill{strategy}`` - any leg filled more than the F1 ``max_minutes`` after the close of its confirmation bar. It must stay at zero: the entry window ends there. A hit is
  logged at WARNING.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Mapping

log = logging.getLogger(__name__)

GEOMETRY_TTL_SECONDS = 7 * 24 * 3600
METRIC_EXPIRED_UNFILLED = "entry_expired_unfilled"
METRIC_LATE_FILL = "late_fill"
METRIC_ENTRY_WAIT = "entry_wait_seconds"
_BAR_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
_FILL_EVENTS = frozenset({"opened", "add", "order_filled"})


def geometry_key(plan_id: str) -> str:
  return f"auto_trade:sl60_geometry:{plan_id}"


def _first_fill_key(plan_id: str) -> str:
  return f"auto_trade:sl60_first_fill:{plan_id}"


def _plan_id(event: Mapping[str, Any]) -> str:
  return str(event.get("group_id") or event.get("candidate_id") or "").strip()


def _strategy_label(plan: Mapping[str, Any]) -> str:
  return str(plan.get("analysis", {}).get("strategy") or "unknown").lower().replace(" ", "_")


async def remember_geometry(client: Any, plan_id: str, measured: Mapping[str, Any]) -> bool:
  """At publication: keep the SL60 case of a plan, so the events that arrive later (``plan_expired``, fills) can be counted by it. Never raises."""
  try:
    case = measured.get("sl60_case")
    if not case:
      return False
    payload = {"case": str(case), "fixed_stop_pips": measured.get("fixed_stop_pips"), "live_state": measured.get("sl60_live_state")}
    await client.set(geometry_key(plan_id), json.dumps(payload), ex=GEOMETRY_TTL_SECONDS)
    return True
  except Exception:
    log.exception("sl60 geometry not remembered plan_id=%s", plan_id)
    return False


async def _load(client: Any, plan_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
  """The plan and its remembered geometry, only for a standard XAU plan that SL60 shaped; None for everything else."""
  from app.autotrade.trade_plan_stream import plan_key

  if not plan_id.startswith("v8:"):
    return None
  geometry_raw = await client.get(geometry_key(plan_id))
  if geometry_raw is None:
    return None
  plan_raw = await client.get(plan_key(plan_id))
  if plan_raw is None:
    return None
  plan = json.loads(plan_raw)
  if str(plan.get("symbol", "")).upper() not in {"XAU", "XAUUSD"} or str(plan.get("exposure_lane") or "") == "scalp":
    return None
  return plan, json.loads(geometry_raw)


async def record_expired_unfilled(client: Any, event: Mapping[str, Any]) -> bool:
  """``plan_expired`` (the executor publishes it only for a plan with no position): count it by strategy and geometry. Never raises."""
  from app.autotrade.lifecycle import increment_metric

  try:
    if str(event.get("type") or "") != "plan_expired":
      return False
    plan_id = _plan_id(event)
    loaded = await _load(client, plan_id)
    if loaded is None:
      return False
    plan, geometry = loaded
    strategy = _strategy_label(plan)
    await increment_metric(client, METRIC_EXPIRED_UNFILLED, symbol="XAU", dimensions={"strategy": strategy, "case": str(geometry.get("case"))})
    log.info(
      "entry_expired_unfilled plan_id=%s strategy=%s case=%s entry_expires_at=%s event_timestamp=%s published_at=%s",
      plan_id, strategy, geometry.get("case"), plan["entry"].get("expires_at"), event.get("timestamp"), plan.get("created_at"),
    )
    return True
  except Exception:
    log.exception("sl60 expired-unfilled counter failed event_type=%s", event.get("type"))
    return False


def late_by_seconds(plan: Mapping[str, Any], filled_at: int, max_minutes: int) -> int:
  """Seconds a fill came after ``max_minutes`` from the close of its confirmation bar; 0 or less when it is in time."""
  analysis = plan["analysis"]
  closed = int(analysis["confirmation_bar_ts"]) + _BAR_SECONDS.get(str(analysis.get("confirmation_timeframe") or "").upper(), 300)
  return int(filled_at) - closed - int(max_minutes) * 60


async def record_fill(client: Any, event: Mapping[str, Any]) -> bool:
  """Every fill leg: ``late_fill`` when it is past its window; the first fill of the plan also writes ``entry_wait_seconds``. Never raises."""
  from app.autotrade import reaction_freshness
  from app.autotrade.lifecycle import increment_metric
  from app.core import instrument_geometry

  try:
    if str(event.get("type") or "") not in _FILL_EVENTS:
      return False
    plan_id = _plan_id(event)
    loaded = await _load(client, plan_id)
    if loaded is None:
      return False
    plan, geometry = loaded
    strategy = _strategy_label(plan)
    filled_at = int(event.get("timestamp") or 0)
    if filled_at <= 0:
      return False
    settings = reaction_freshness.freshness_settings(instrument_geometry.instrument_runtime("XAU"))
    metrics_key = f"auto_trade:metrics:XAU:{METRIC_ENTRY_WAIT}"
    if await client.set(_first_fill_key(plan_id), str(filled_at), ex=GEOMETRY_TTL_SECONDS, nx=True):
      wait = max(0, filled_at - int(plan["created_at"]))
      await client.hincrby(metrics_key, f"strategy={strategy}:count", 1)
      await client.hincrby(metrics_key, f"strategy={strategy}:sum", wait)
      log.info("entry_wait_seconds plan_id=%s strategy=%s case=%s seconds=%s", plan_id, strategy, geometry.get("case"), wait)
    if settings.enforced:
      late = late_by_seconds(plan, filled_at, settings.max_minutes)
      if late > 0:
        await increment_metric(client, METRIC_LATE_FILL, symbol="XAU", dimensions={"strategy": strategy})
        log.warning(
          "late_fill plan_id=%s strategy=%s late_seconds=%s max_minutes=%s entry_expires_at=%s filled_at=%s",
          plan_id, strategy, late, settings.max_minutes, plan["entry"].get("expires_at"), filled_at,
        )
        return True
    return False
  except Exception:
    log.exception("sl60 fill measurement failed event_type=%s", event.get("type"))
    return False
