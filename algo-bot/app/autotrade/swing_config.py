"""PR-SW1: settings of the HTF swing lane (``auto_algo.strategies.technique.htf_swing``), validated when the configuration loads.

``risk_percent`` is the owner's rule (9 Dec 2026): the swing plan risks exactly 2% of equity at its stop. Any other value fails loading until the owner changes the
rule, so a typo can never resize the book. This module imports nothing from app: app.core.config validates the section with it while the configuration is loading.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

REQUIRED_RISK_PERCENT = Decimal("2.0")
DEFAULT_STOP_TOLERANCE_PIPS = 10.0
_KNOWN_KEYS = frozenset({"enabled", "risk_percent", "max_stop_tolerance_pips"})


class SwingConfigError(ValueError):
  """``auto_algo.strategies.technique.htf_swing`` holds an unknown key or an unusable value."""


@dataclass(frozen=True)
class SwingSettings:
  enabled: bool = False
  risk_percent: Decimal = REQUIRED_RISK_PERCENT
  # entry.max_stop_distance = the plan's own worst-fill stop distance plus this much room for a market leg's quote.
  max_stop_tolerance_pips: float = DEFAULT_STOP_TOLERANCE_PIPS


def parse_swing_settings(section: Any) -> SwingSettings:
  """An absent section is a disabled lane; anything present must be exactly right."""
  if section is None:
    return SwingSettings()
  if not isinstance(section, Mapping):
    if not callable(getattr(section, "items", None)):
      raise SwingConfigError(f"auto_algo.strategies.technique.htf_swing must be a mapping, got {section!r}")
    section = dict(section.items())
  unknown = sorted(set(section) - _KNOWN_KEYS)
  if unknown:
    raise SwingConfigError(f"auto_algo.strategies.technique.htf_swing has unknown keys {unknown}")
  enabled = section.get("enabled", False)
  if not isinstance(enabled, bool):
    raise SwingConfigError(f"htf_swing.enabled must be true or false, got {enabled!r}")
  raw_risk = section.get("risk_percent")
  try:
    risk = None if raw_risk is None or isinstance(raw_risk, bool) else Decimal(str(raw_risk))
  except InvalidOperation:
    risk = None
  if risk != REQUIRED_RISK_PERCENT:
    raise SwingConfigError(f"htf_swing.risk_percent must be exactly {REQUIRED_RISK_PERCENT} (owner rule 9 Dec 2026), got {raw_risk!r}")
  tolerance = section.get("max_stop_tolerance_pips", DEFAULT_STOP_TOLERANCE_PIPS)
  if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not 0 <= tolerance <= 50:
    raise SwingConfigError(f"htf_swing.max_stop_tolerance_pips must be a number 0-50, got {tolerance!r}")
  return SwingSettings(enabled=enabled, risk_percent=risk, max_stop_tolerance_pips=float(tolerance))


def swing_settings(cfg: Any) -> SwingSettings:
  technique = getattr(getattr(getattr(cfg, "auto_algo", None), "strategies", None), "technique", None)
  return parse_swing_settings(getattr(technique, "htf_swing", None))
