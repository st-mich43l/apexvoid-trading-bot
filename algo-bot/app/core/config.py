"""Native YAML configuration composition for the Python service."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

import yaml

from app.core.config_schema import ConfigNode, native_config


class ConfigurationError(RuntimeError):
  """Raised when the configured YAML document cannot be loaded safely."""


def _default_config_path() -> Path:
  # /config is the container mount.  The repository fallback keeps local
  # tests and one-shot tools usable without an environment-specific setting.
  mounted = Path("/config/apexvoid.yml")
  if mounted.is_file():
    return mounted
  return Path(__file__).resolve().parents[3] / "config" / "apexvoid.yml"


def _deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
  for key, value in overlay.items():
    if isinstance(value, Mapping) and isinstance(base.get(key), dict):
      _deep_merge(base[key], value)
    else:
      base[key] = deepcopy(value)
  return base


def _read_yaml(path: Path) -> dict[str, Any]:
  try:
    with path.open("r", encoding="utf-8") as handle:
      value = yaml.safe_load(handle) or {}
  except OSError as exc:
    raise ConfigurationError(f"cannot read configuration file {path}") from exc
  if not isinstance(value, dict):
    raise ConfigurationError(f"configuration root must be a mapping: {path}")
  return value


def _load_document(path: Path, seen: set[Path] | None = None) -> dict[str, Any]:
  seen = set() if seen is None else seen
  path = path.resolve()
  if path in seen:
    raise ConfigurationError(f"configuration include cycle at {path}")
  seen.add(path)
  document = _read_yaml(path)
  result: dict[str, Any] = {}
  for include in document.pop("includes", []) or []:
    include_path = (path.parent / str(include)).resolve()
    _deep_merge(result, _load_document(include_path, seen))
  _deep_merge(result, document)
  seen.remove(path)
  return result


def _set_path(document: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
  cursor = document
  for component in path[:-1]:
    child = cursor.setdefault(component, {})
    if not isinstance(child, dict):
      raise ConfigurationError("configuration secret path collides with a scalar")
    cursor = child
  cursor[path[-1]] = value


def _apply_secrets(document: dict[str, Any]) -> None:
  # Secrets are accepted only through their explicit ENV contract.  Tuning
  # values are intentionally never imported from the environment.
  if token := os.getenv("TELEGRAM_BOT_TOKEN"):
    _set_path(document, ("telegram", "bot_token"), token)
  if token := os.getenv("SCANNER_TELEGRAM_BOT_TOKEN"):
    _set_path(document, ("telegram", "scanner_telegram_bot_token"), token)
  telegram = document.setdefault("telegram", {})
  if isinstance(telegram, dict):
    telegram.setdefault("bot_token", os.getenv("TELEGRAM_BOT_TOKEN"))
    telegram.setdefault("scanner_telegram_bot_token", os.getenv("SCANNER_TELEGRAM_BOT_TOKEN"))
    telegram.setdefault("telegram_owner_id", _optional_int(os.getenv("TELEGRAM_OWNER_ID")))
    # Channel ids are deployment identity, not tuning: the YAML carries only a
    # placeholder VIP id, so the real one must come from the environment.
    if vip := _optional_int(os.getenv("SIGNAL_VIP_CHANNEL_ID")):
      telegram["telegram_channel_id"] = vip
    if public := _optional_int(os.getenv("SIGNAL_PUBLIC_CHANNEL_ID")):
      telegram["signal_public_channel_id"] = public
    presentation = telegram.setdefault("presentation", {})
    if isinstance(presentation, dict):
      presentation.setdefault("seq_reset_tz", document.get("runtime", {}).get("timezone", "UTC"))
      presentation.setdefault("anthropic_api_key", os.getenv("ANTHROPIC_API_KEY"))
  analysis = document.setdefault("analysis", {})
  if isinstance(analysis, dict):
    tiingo = analysis.setdefault("tiingo", {})
    if isinstance(tiingo, dict):
      tiingo.setdefault("api_key", os.getenv("TIINGO_API_KEY"))
  if password := os.getenv("POSTGRES_PASSWORD"):
    postgres = document.setdefault("runtime", {}).setdefault("postgres", {})
    if isinstance(postgres, dict):
      postgres["password"] = password
  postgres = document.setdefault("runtime", {}).setdefault("postgres", {})
  if isinstance(postgres, dict):
    if database_url := os.getenv("DATABASE_URL"):
      postgres["url"] = database_url
    elif "url" not in postgres:
      user = postgres.get("username", "apexvoid")
      password = postgres.get("password", "")
      host = postgres.get("host", "postgres")
      port = postgres.get("port", 5432)
      database = postgres.get("database", "signals")
      postgres["url"] = f"postgresql://{user}:{password}@{host}:{port}/{database}"


def _optional_int(value: str | None) -> int | None:
  if value in (None, ""):
    return None
  try:
    return int(value)
  except ValueError as exc:
    raise ConfigurationError("TELEGRAM_OWNER_ID must be an integer") from exc


def load_runtime_config(path: str | os.PathLike[str] | None = None) -> ConfigNode:
  selected = Path(path or os.getenv("APEXVOID_CONFIG_FILE") or _default_config_path())
  document = _load_document(selected)
  _apply_secrets(document)
  config = native_config(document)
  # X3: an invalid execution.xau_ladder.auto_ratios fails loading with a clear error, never a silent fallback to the default split.
  from app.autotrade.xau_ladder import LadderConfigError, parse_auto_ratios

  try:
    parse_auto_ratios(getattr(getattr(getattr(config, "execution", None), "xau_ladder", None), "auto_ratios", None))
  except LadderConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  # RC-1: an invalid execution.entry_risk (unknown key, a ceiling of zero, a refused invariant) fails loading, never a silent fallback to a different ceiling.
  from app.autotrade.risk_capped_entry import EntryRiskConfigError, parse_entry_risk

  try:
    parse_entry_risk(getattr(getattr(config, "execution", None), "entry_risk", None))
  except EntryRiskConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  _validate_reaction_freshness(config)
  _validate_confirmed_entry(config)
  _validate_entry_risk_geometry(config)
  _validate_auto_sizing(config)
  # ACC1: a bad recon section fails loading, never a silently different alert threshold.
  from app.autotrade.recon import ReconConfigError, parse_recon

  try:
    parse_recon(getattr(config, "recon", None))
  except ReconConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  # GATE1: a bad live_risk_tiers / day_brake section fails loading, never a silently different risk.
  from app.autotrade.live_gate import GateConfigError, parse_brake, parse_tiers

  try:
    parse_tiers(getattr(config, "live_risk_tiers", None))
    parse_brake(getattr(config, "day_brake", None))
  except GateConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  # PR-SW1: the swing lane's risk is the owner's fixed 2%; any other value (or an unknown key) fails loading.
  from app.autotrade.swing_config import SwingConfigError, swing_settings

  try:
    swing_settings(config)
  except SwingConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  return config


def _validate_reaction_freshness(config: ConfigNode) -> None:
  """F1: the global execution.reaction_freshness and every instrument's effective one must parse; a bad value fails loading, never silently disables the rule."""
  from app.autotrade.reaction_freshness import ReactionFreshnessConfigError, freshness_settings
  from app.runtime.instruments import enabled_instruments, for_instrument

  symbols = () if getattr(config, "instruments", None) is None else enabled_instruments(config)
  try:
    freshness_settings(config)
    for symbol in symbols:
      freshness_settings(for_instrument(config, symbol))
  except ReactionFreshnessConfigError as exc:
    raise ConfigurationError(str(exc)) from exc


def _validate_confirmed_entry(config: ConfigNode) -> None:
  """PR-Q2: execution.confirmed_entry must parse, and every enabled instrument must have a stop rule and a noise buffer for every strategy it routes to the CHoCH entry."""
  from app.autotrade.confirmed_entry import CHOCH_VARIANTS, ConfirmedEntryConfigError, baseline_of, noise_of, settings_of, stop_bounds
  from app.runtime.instruments import enabled_instruments, for_instrument

  symbols = () if getattr(config, "instruments", None) is None else enabled_instruments(config)
  try:
    baseline_of(config)
    table = settings_of(config)
    for strategy_id, row in table.items():
      for symbol, variant in row.items():
        if variant in CHOCH_VARIANTS and symbol in symbols:
          inst = for_instrument(config, symbol)
          stop_bounds(inst)
          noise_of(inst, strategy_id, pip=inst.units.pip_size)
  except ConfirmedEntryConfigError as exc:
    raise ConfigurationError(str(exc)) from exc
  from app.autotrade.geometry_guard import GeometryBaselineError, baseline_of as geometry_baseline_of

  try:
    geometry_baseline_of(config)
  except GeometryBaselineError as exc:
    raise ConfigurationError(str(exc)) from exc
  from app.autotrade.selection_guard import SelectionRulesError, rules_of as selection_rules_of

  try:
    selection_rules_of(config)
  except SelectionRulesError as exc:
    raise ConfigurationError(str(exc)) from exc


def _validate_auto_sizing(config: ConfigNode) -> None:
  """LOT1: every instrument's effective ``execution.auto_sizing`` must parse; a bad value fails loading."""
  from app.autotrade.live_gate import GateConfigError, min_lots_after_multipliers
  from app.runtime.instruments import enabled_instruments, for_instrument

  symbols = () if getattr(config, "instruments", None) is None else enabled_instruments(config)
  try:
    min_lots_after_multipliers(config)
    for symbol in symbols:
      min_lots_after_multipliers(for_instrument(config, symbol))
  except GateConfigError as exc:
    raise ConfigurationError(str(exc)) from exc


def _validate_entry_risk_geometry(config: ConfigNode) -> None:
  """SL60: every instrument's effective enforced ``execution.entry_risk`` must match the ladder step and the risk-leg distance the planner really uses."""
  from app.autotrade.risk_capped_entry import EntryRiskConfigError, entry_risk_settings, validate_entry_risk_geometry
  from app.autotrade.xau_ladder import ladder_settings
  from app.runtime.instruments import enabled_instruments, for_instrument

  symbols = () if getattr(config, "instruments", None) is None else enabled_instruments(config)
  try:
    for symbol in symbols:
      instrument = for_instrument(config, symbol)
      risk_leg = getattr(getattr(instrument, "execution", None), "reaction_risk_leg", None)
      validate_entry_risk_geometry(
        entry_risk_settings(instrument),
        ladder_spacing_pips=ladder_settings(instrument).min_spacing_pips,
        risk_leg_pips=getattr(risk_leg, "pips_from_stop", None) if risk_leg is not None and getattr(risk_leg, "enabled", False) else None,
      )
  except EntryRiskConfigError as exc:
    raise ConfigurationError(str(exc)) from exc


runtime_config = load_runtime_config()

__all__ = ["ConfigurationError", "ConfigNode", "load_runtime_config", "runtime_config"]
