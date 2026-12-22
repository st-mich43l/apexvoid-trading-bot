"""PR-Q2b: the live check of ``execution.entry_risk.case_a: refuse`` (XAU), a report on ``/recon`` and nothing more.

``execution.geometry_baseline`` holds the replay row the change was shipped on, per case: the mean R and the number of entries of the shipped geometry. Once the live plans
of the new geometry have BOTH ``GUARD_MIN_ENTRIES`` settled entries and ``GUARD_MIN_SECONDS`` behind them, ``/recon`` prints the live mean R of each case next to its replay row.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

GUARD_MIN_ENTRIES = 30
GUARD_MIN_SECONDS = 21 * 86400
VARIANT = "g2"
# Settled broker-deal results of the plans admitted under the shipped geometry, with the SL60 case of each plan.
GEOMETRY_SQL = (
  "SELECT r.symbol, r.closed_at, r.net_r, COALESCE(s.admission->>'sl60_case', '') AS sl60_case "
  "FROM auto_trade_results r JOIN auto_trade_plan_snapshots s ON s.plan_id = r.group_id "
  "WHERE r.trade_stream = 'algo_auto' AND r.exit_source = 'broker_deal' AND r.net_r IS NOT NULL AND r.group_id NOT LIKE 'unattributed:%' "
  "AND s.admission->>'geometry_variant' = '" + VARIANT + "' ORDER BY r.closed_at"
)


class GeometryBaselineError(ValueError):
  """``execution.geometry_baseline`` is not ``{SYMBOL: {case: {mean_r: number, entries: integer}}}``."""


@dataclass(frozen=True)
class Baseline:
  mean_r: float
  entries: int


def _mapping(section: Any, name: str) -> Mapping[str, Any]:
  if isinstance(section, Mapping):
    return section
  if callable(getattr(section, "items", None)):  # a ConfigNode
    return dict(section.items())
  raise GeometryBaselineError(f"{name} must be a mapping, got {section!r}")


def parse_baseline(section: Any) -> dict[str, dict[str, Baseline]]:
  if section is None:
    return {}
  out: dict[str, dict[str, Baseline]] = {}
  for symbol, cases in _mapping(section, "execution.geometry_baseline").items():
    row: dict[str, Baseline] = {}
    for case, value in _mapping(cases, f"execution.geometry_baseline.{symbol}").items():
      fields = _mapping(value, f"execution.geometry_baseline.{symbol}.{case}")
      mean_r, entries = fields.get("mean_r"), fields.get("entries")
      if isinstance(mean_r, bool) or not isinstance(mean_r, (int, float)) or isinstance(entries, bool) or not isinstance(entries, int) or entries < 0:
        raise GeometryBaselineError(f"execution.geometry_baseline.{symbol}.{case} needs a number mean_r and an integer entries, got {value!r}")
      row[str(case)] = Baseline(float(mean_r), int(entries))
    out[str(symbol).upper()] = row
  return out


def baseline_of(cfg: Any | None) -> dict[str, dict[str, Baseline]]:
  return parse_baseline(getattr(getattr(cfg, "execution", None), "geometry_baseline", None))


async def load_rows() -> list[dict]:
  from app.persistence import store

  async with store._connect() as db:
    return [dict(row) for row in await db.fetch(GEOMETRY_SQL)]


def guard_lines(cfg: Any | None, rows: Sequence[Mapping[str, Any]], *, now: float) -> list[str]:
  """The report lines, or none when no baseline is configured."""
  baseline = baseline_of(cfg)
  if not baseline:
    return []
  lines = ["", f"<b>XAU geometry (case a refused): live vs replay</b>"]
  for symbol, cases in sorted(baseline.items()):
    mine = [row for row in rows if str(row["symbol"]).upper() == symbol]
    first = min((int(row["closed_at"]) for row in mine), default=None)
    days = 0 if first is None else int((now - first) // 86400)
    if len(mine) < GUARD_MIN_ENTRIES or first is None or now - first < GUARD_MIN_SECONDS:
      lines.append(f"{symbol}: {len(mine)} of {GUARD_MIN_ENTRIES} settled entries, {days} of {GUARD_MIN_SECONDS // 86400} days")
      continue
    for case in sorted(set(cases) | {str(row["sl60_case"]) for row in mine}):
      live = [float(row["net_r"]) for row in mine if str(row["sl60_case"]) == case]
      before = cases.get(case)
      replay = "n/a" if before is None else f"{before.mean_r:+.2f}R over {before.entries}"
      lines.append(f"{symbol} case {case or '?'}: live {'n/a' if not live else f'{sum(live) / len(live):+.2f}R'} over {len(live)} · replay {replay}")
  return lines
