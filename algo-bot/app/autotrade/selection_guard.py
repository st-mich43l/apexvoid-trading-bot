"""PR-SEL2: the live check of the three setup-selection rules the Analysis Engine applies to the zone strategies, a report on ``/recon`` and one owner message.

The rules (analysis-engine, ``config/analysis.yml``): R1 ``require_location`` (supply, demand, order_block, fvg), R2 ``refuse_against_h1_trend`` (fvg), R3
``minimum_departure_atr`` (order_block). They only refuse setups; the Algo Bot trades what is published, as it always did. ``execution.selection_rules`` holds, per rule,
the rows of the SEL1 study (``algo-bot/scripts/sel1_setup_selection.py``) the rule was shipped on:

* ``kept_baseline``    live mean R and trades of the setups the rule keeps (SEL1 B: broker-settled trades 29 Sep - 18 Dec),
* ``pre_baseline``     the same for every setup of the rule's strategies, before the rule,
* ``refused_replay``   what the setups the rule refuses did in the replay (PAR1 execution model, 1 Sep - 18 Dec), which never trade live.

``/recon`` prints, per rule, the live mean R of the settled trades of the rule's strategies since each strategy's current version went live, next to those rows. After
``GUARD_MIN_ENTRIES`` live trades, if that mean is not better than the pre-deploy baseline the rule is flagged on ``/recon`` and the owner is told once. Nothing here changes
a rule, a size or an order: the owner decides.

Limits, printed with the report: the trades of a rule's strategies are kept by every rule of that strategy (fvg is judged by R1 and R2, order_block by R1 and R3), so the
live mean is the strategies' mean with all their rules, and the baselines are the rule's own SEL1 rows.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

GUARD_MIN_ENTRIES = 30
FLAG_KEY_PREFIX = "autotrade:selection_guard:flag"
KNOWN_STRATEGIES = ("supply", "demand", "order_block", "fvg")


class SelectionRulesError(ValueError):
  """``execution.selection_rules`` is malformed."""


@dataclass(frozen=True)
class Row:
  mean_r: float
  entries: int


@dataclass(frozen=True)
class Rule:
  rule_id: str
  label: str
  strategies: tuple[str, ...]
  kept: Row
  pre: Row
  refused: Row


def _mapping(section: Any, name: str) -> Mapping[str, Any]:
  if isinstance(section, Mapping):
    return section
  if callable(getattr(section, "items", None)):  # a ConfigNode
    return dict(section.items())
  raise SelectionRulesError(f"{name} must be a mapping, got {section!r}")


def _row(section: Any, name: str) -> Row:
  fields = _mapping(section, name)
  mean_r, entries = fields.get("mean_r"), fields.get("entries")
  if isinstance(mean_r, bool) or not isinstance(mean_r, (int, float)) or isinstance(entries, bool) or not isinstance(entries, int) or entries < 0:
    raise SelectionRulesError(f"{name} needs a number mean_r and an integer entries, got {section!r}")
  return Row(float(mean_r), int(entries))


def parse_rules(section: Any) -> dict[str, Rule]:
  """``{rule id: Rule}``; none when the section is absent. A strategy outside the four zone strategies or an unknown field fails loading."""
  if section is None:
    return {}
  out: dict[str, Rule] = {}
  for rule_id, raw in _mapping(section, "execution.selection_rules").items():
    where = f"execution.selection_rules.{rule_id}"
    fields = dict(_mapping(raw, where))
    unknown = set(fields) - {"label", "strategies", "kept_baseline", "pre_baseline", "refused_replay"}
    if unknown:
      raise SelectionRulesError(f"{where} has unknown keys {sorted(unknown)}")
    strategies = fields.get("strategies")
    if not isinstance(strategies, (list, tuple)) or not strategies or any(str(s) not in KNOWN_STRATEGIES for s in strategies):
      raise SelectionRulesError(f"{where}.strategies must be a non-empty list of {list(KNOWN_STRATEGIES)}, got {strategies!r}")
    label = fields.get("label")
    if not isinstance(label, str) or not label:
      raise SelectionRulesError(f"{where}.label must be a string")
    out[str(rule_id)] = Rule(
      str(rule_id), label, tuple(str(s) for s in strategies),
      _row(fields.get("kept_baseline"), f"{where}.kept_baseline"), _row(fields.get("pre_baseline"), f"{where}.pre_baseline"), _row(fields.get("refused_replay"), f"{where}.refused_replay"),
    )
  return out


def rules_of(cfg: Any | None) -> dict[str, Rule]:
  return parse_rules(getattr(getattr(cfg, "execution", None), "selection_rules", None))


def _since_of(rule: Rule, starts: Mapping[str, int]) -> dict[str, int]:
  return {strategy: int(starts.get(strategy, 0)) for strategy in rule.strategies}


def live_trades(rule: Rule, settled: Sequence[Mapping[str, Any]], starts: Mapping[str, int]) -> list[float]:
  """The net R of the settled trades of the rule's strategies closed since each strategy's current version went live."""
  since = _since_of(rule, starts)
  return [float(row["net_r"]) for row in settled if str(row.get("strategy_id")) in since and int(row["closed_at"]) >= since[str(row["strategy_id"])]]


def verdict(rule: Rule, trades: Sequence[float]) -> str:
  """``waiting`` below the minimum entries, else ``better`` or ``not_better`` than the pre-deploy baseline (a mean equal to it is not better)."""
  if len(trades) < GUARD_MIN_ENTRIES:
    return "waiting"
  return "better" if sum(trades) / len(trades) > rule.pre.mean_r else "not_better"


def _fmt(row: Row) -> str:
  return f"{row.mean_r:+.2f}R over {row.entries}"


def rule_line(rule: Rule, trades: Sequence[float]) -> str:
  state = verdict(rule, trades)
  live = "n/a" if not trades else f"{sum(trades) / len(trades):+.2f}R"
  head = f"{rule.rule_id} {rule.label}: live kept {live} over {len(trades)}"
  if state == "waiting":
    head += f" (below {GUARD_MIN_ENTRIES} trades)"
  elif state == "not_better":
    head += f" ⚠️ NOT better than the pre-deploy {_fmt(rule.pre)}"
  return f"{head} · SEL1 kept {_fmt(rule.kept)} · pre {_fmt(rule.pre)} · refused (replay, never traded) {_fmt(rule.refused)}"


async def guard_lines(
  client: Any, cfg: Any | None, settled: Sequence[Mapping[str, Any]], *, now: float, versions: Callable[[str], Awaitable[int]] | None = None,
  notify: Callable[[str], Awaitable[None]] | None = None,
) -> list[str]:
  """The report lines (none without a configured rule). ``versions(strategy)`` is the time its current version went live; ``notify`` tells the owner once per rule and version set."""
  rules = rules_of(cfg)
  if not rules:
    return []
  if versions is None:
    from app.autotrade import live_gate

    async def versions(strategy: str) -> int:  # noqa: F811 - the production lookup
      return await live_gate.version_start(client, strategy, version=live_gate.configured_version(strategy), now=now)

  starts = {strategy: await versions(strategy) for strategy in sorted({s for rule in rules.values() for s in rule.strategies})}
  lines = ["", "<b>Setup-selection rules (live vs SEL1 / replay)</b>"]
  for rule_id in sorted(rules):
    rule = rules[rule_id]
    trades = live_trades(rule, settled, starts)
    lines.append(rule_line(rule, trades))
    if verdict(rule, trades) == "not_better" and notify is not None:
      key = f"{FLAG_KEY_PREFIX}:{rule_id}:" + ",".join(f"{s}@{starts[s]}" for s in rule.strategies)
      if await client.set(key, int(now), nx=True):
        try:
          await notify(f"⚠️ Selection rule {rule_id} ({rule.label}): live mean {sum(trades) / len(trades):+.2f}R over {len(trades)} trades since deploy is not better than the pre-deploy {_fmt(rule.pre)}. Report only: nothing was changed.")
        except Exception:  # noqa: BLE001
          log.exception("selection guard owner message failed")
  lines.append("A rule's strategies are kept by every rule they carry (fvg: R1+R2, order_block: R1+R3); the SEL1 rows are each rule's own.")
  return lines
