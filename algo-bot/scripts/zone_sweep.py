#!/usr/bin/env python3
"""Parameter sweep for the zone strategies (Demand, Supply, Flip Zone) on the Analysis Engine's own replay captures. Research tooling: it changes no strategy, no configuration of the repository.

For each variant it copies ``config/`` to a scratch directory, edits ONE leaf of ``analysis.strategies.{demand,supply}`` (the same value in both: they are mirrors) or of ``flip_zone``,
switches every other strategy off (their candidates do not depend on each other: ``replaycapture`` independence tests), replays every XAU capture with ``cmd/replay -envelopes-out`` and simulates
the published setups on the capture's M5 bars with the PAR1 simulation (first touch of the entry band inside a 60 minute entry window, the published structural invalidation as the stop, ladder 1R-4R
40/20/20/20 with break-even after 1R, $0.30 spread; a bar that reaches stop and target counts as the stop).

What it cannot tell you, and the report says so: the captures are short (days, not weeks) and overlap; the simulation is M5, not M1; the stop is the structural one, not the one the plan builder
publishes; every figure is one regime. A variant that looks better here is a lead to check on a longer capture, never a change to ship on this alone.

    go build -o /tmp/replay ./analysis-engine/cmd/replay        (from the repository root)
    python algo-bot/scripts/zone_sweep.py --replay /tmp/replay --out /tmp/sweep
    python algo-bot/scripts/zone_sweep.py --selftest
"""

from __future__ import annotations

import argparse
import glob
import json
import random
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import par1_study as study  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
KEEP = ("demand", "supply", "flip_zone")
ENTRY_WINDOW = 3600

# leaf -> values tried (the shipped value is always the baseline run)
ZONE_SWEEP = {
  "minimum_zone_strength": ["weak", "moderate", "strong"],
  "maximum_zone_touches": [1, 2, 3, 0],
  "entry_max_depth_fraction": [0.25, 0.5, 0.75, 1.0],
  "invalidation_buffer_atr": [0.25, 0.5, 1.0, 1.5],
  "maximum_entry_atr": [1.0, 2.0, 3.0],
  "reaction_lookback_bars": [1, 3, 5],
  "engulfing_minimum_range_atr": [0.3, 0.5, 0.8],
  "confluence_floor": [1, 2, 3],
  "displacement_atr_mult": [1.0, 1.5, 2.0],
  "maximum_zone_atr": [2.0, 3.0, 5.0],
  "structure_timeframes": [["M15", "H1"], ["M5", "M15", "H1"], ["H1"]],
}
FLIP_SWEEP = {
  "breakout_accept_bars": [1, 2, 3],
  "invalidation_buffer_atr": [0.25, 0.5, 1.0],
  "structure_timeframes": [["M15", "H1"], ["M5", "M15", "H1"], ["H1"]],
}


def block_range(lines: list[str], name: str) -> tuple[int, int]:
  """The line range of ``analysis.strategies.<name>`` in analysis.yml (children are indented by 6)."""
  start = next(i for i, line in enumerate(lines) if line == f"    {name}:")
  end = next((i for i in range(start + 1, len(lines)) if re.match(r"^    [A-Za-z_]+:", lines[i]) or re.match(r"^  [A-Za-z_]+:", lines[i])), len(lines))
  return start, end


def yaml_value(value) -> str:
  return "[" + ", ".join(str(v) for v in value) + "]" if isinstance(value, list) else str(value)


def edit_block(lines: list[str], name: str, leaf: str, value) -> list[str]:
  start, end = block_range(lines, name)
  for i in range(start + 1, end):
    if re.match(rf"^      {re.escape(leaf)}:", lines[i]):
      lines[i] = f"      {leaf}: {yaml_value(value)}"
      return lines
  lines.insert(start + 1, f"      {leaf}: {yaml_value(value)}")
  return lines


def variant_config(base: Path, target: Path, edits: dict[str, dict[str, object]]) -> Path:
  """A copy of the configuration with every strategy but the zone ones disabled and ``edits`` ({strategy: {leaf: value}}) applied. Returns its apexvoid.yml."""
  if target.exists():
    shutil.rmtree(target)
  shutil.copytree(base, target, ignore=shutil.ignore_patterns("scripts"))
  path = target / "analysis.yml"
  lines = path.read_text(encoding="utf-8").split("\n")
  names = [m.group(1) for line in lines if (m := re.match(r"^    ([a-z_0-9]+):$", line))]
  strategies_at = next(i for i, line in enumerate(lines) if line == "  strategies:")
  for name in names:
    try:
      start, end = block_range(lines, name)
    except StopIteration:
      continue
    if start < strategies_at or name in KEEP:
      continue
    for i in range(start + 1, end):
      if re.match(r"^      enabled:", lines[i]):
        lines[i] = "      enabled: false"
        break
  for strategy, leaves in edits.items():
    for leaf, value in leaves.items():
      lines = edit_block(lines, strategy, leaf, value)
  path.write_text("\n".join(lines), encoding="utf-8")
  return target / "apexvoid.yml"


def replay_all(replay: str, config: Path, captures: list[str], out: Path) -> dict[str, list[dict]]:
  out.mkdir(parents=True, exist_ok=True)
  found: dict[str, list[dict]] = {}
  for capture in captures:
    name = Path(capture).stem
    target = out / f"{name}.jsonl"
    done = subprocess.run([replay, "-capture", capture, "-config", str(config), "-envelopes-out", str(target)], capture_output=True, text=True, timeout=900, check=False)
    if done.returncode != 0:
      raise SystemExit(f"replay failed on {name}: {done.stderr.strip()[-300:]}")
    found[capture] = [json.loads(line)["payload"] for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
  return found


def simulate_all(found: dict[str, list[dict]], captures: dict[str, dict]) -> list[dict]:
  """One row per distinct setup (strategy, direction, created_at), simulated on the longest capture that produced it."""
  best: dict[tuple, tuple[str, dict]] = {}
  for capture, payloads in found.items():
    end = captures[capture]["timeframes"]["M5"][-1][0]
    for p in payloads:
      key = (p["strategy"], p["direction"], int(p["created_at"]))
      if key not in best or end > captures[best[key][0]]["timeframes"]["M5"][-1][0]:
        best[key] = (capture, p)
  rows = []
  for (strategy, direction, created), (capture, p) in sorted(best.items()):
    bars = captures[capture]["timeframes"]["M5"]
    e = p["entry"]
    setup = study.Setup("go", strategy, strategy, direction, created + 300, int(p["expires_at"]), float(e["low"]), float(e["high"]), float(p["invalidation"]["price"]), False)
    trade = study.simulate(setup, bars, ENTRY_WINDOW)
    rows.append({"strategy": strategy, "direction": direction, "created": created, "filled": trade.filled, "r": trade.net_r if trade.filled else None, "outcome": trade.outcome,
                 "stop_pips": abs(float(e["high"]) - float(p["invalidation"]["price"])) / 0.1})
  return rows


def summary(rows: list[dict], strategies: tuple[str, ...]) -> dict:
  chosen = [r for r in rows if r["strategy"] in strategies]
  fills = [r["r"] for r in chosen if r["filled"]]
  mean = sum(fills) / len(fills) if fills else 0.0
  rng = random.Random(7)
  boot = sorted(sum(rng.choices(fills, k=len(fills))) / len(fills) for _ in range(2000)) if len(fills) >= 5 else []
  return {"setups": len(chosen), "fills": len(fills), "win": round(100 * sum(r > 0 for r in fills) / len(fills), 1) if fills else 0.0, "net_r": round(sum(fills), 2),
          "exp": round(mean, 3), "lo": round(boot[int(0.025 * len(boot))], 2) if boot else None, "hi": round(boot[int(0.975 * len(boot))], 2) if boot else None}


def fmt(s: dict) -> str:
  band = "n/a" if s["lo"] is None else f"[{s['lo']:+.2f}, {s['hi']:+.2f}]"
  return f"{s['setups']:3d} setups {s['fills']:3d} fills {s['win']:5.1f}% win {s['net_r']:+7.2f}R {s['exp']:+.3f}R/trade 95% {band}"


GROUPS = {"demand": ("demand",), "supply": ("supply",), "zones (d+s)": ("demand", "supply"), "flip_zone": ("flip_zone",)}


def run_variant(args, base_rows: bool, label: str, edits: dict, captures_data: dict, captures: list[str], work: Path) -> dict:
  config = variant_config(ROOT / "config", work / label / "config", edits)
  found = replay_all(args.replay, config, captures, work / label / "out")
  rows = simulate_all(found, captures_data)
  return {"label": label, "edits": edits, **{name: summary(rows, strategies) for name, strategies in GROUPS.items()}, "rows": rows}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--replay")
  parser.add_argument("--out")
  parser.add_argument("--captures", default=str(ROOT / "analysis-engine" / "internal" / "replaycapture" / "testdata" / "*xau*.json"))
  parser.add_argument("--jobs", type=int, default=4)
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not args.replay or not args.out:
    sys.exit("--replay and --out are required")
  captures = sorted(c for c in glob.glob(args.captures) if "htf_swing" not in c)
  data = {c: json.loads(Path(c).read_text(encoding="utf-8")) for c in captures}
  data = {c: d for c, d in data.items() if "M5" in d["timeframes"]}
  captures = sorted(data)
  work = Path(args.out)
  variants: list[tuple[str, dict]] = [("baseline", {})]
  for leaf, values in ZONE_SWEEP.items():
    for value in values:
      variants.append((f"zones {leaf}={yaml_value(value)}", {"demand": {leaf: value}, "supply": {leaf: value}}))
  for leaf, values in FLIP_SWEEP.items():
    for value in values:
      variants.append((f"flip {leaf}={yaml_value(value)}", {"flip_zone": {leaf: value}}))
  safe = lambda s: re.sub(r"[^A-Za-z0-9_.=-]+", "_", s)
  with ThreadPoolExecutor(max_workers=args.jobs) as pool:
    results = list(pool.map(lambda v: run_variant(args, False, safe(v[0]), v[1], data, captures, work), variants))
  names = {safe(v[0]): v[0] for v in variants}
  lines = [f"# Zone strategy sweep: {len(captures)} XAU captures, {len(variants)} variants", "", "Entry window 60 min, structural stop, ladder 1R-4R 40/20/20/20 on M5, $0.30 spread. 95% = bootstrap interval of the mean R per fill.", ""]
  for group in GROUPS:
    base = next(r for r in results if r["label"] == "baseline")
    lines += [f"## {group}", "", f"baseline: {fmt(base[group])}", ""]
    for r in results:
      if r["label"] == "baseline":
        continue
      if group == "flip_zone" and not r["label"].startswith("flip"):
        continue
      if group != "flip_zone" and not r["label"].startswith("zones"):
        continue
      delta = r[group]["exp"] - base[group]["exp"]
      lines.append(f"- {names[r['label']]:48s} {fmt(r[group])}  Δ {delta:+.3f}R")
    lines.append("")
  (work / "report.md").write_text("\n".join(lines), encoding="utf-8")
  (work / "results.json").write_text(json.dumps([{k: v for k, v in r.items() if k != "rows"} for r in results]), encoding="utf-8")
  print("\n".join(lines))


def selftest() -> None:
  text = "\n".join(["analysis:", "  strategies:", "    demand:", "      version: v13", "      enabled: true", "      maximum_zone_touches: 2", "      structure_timeframes: [M5, M15, H1]",
                    "    fvg:", "      version: v5", "      enabled: true", "    flip_zone:", "      enabled: true", "      breakout_accept_bars: 2", "  other:", "    fvg:", "      enabled: true"])
  lines = text.split("\n")
  lines = edit_block(lines, "demand", "maximum_zone_touches", 3)
  lines = edit_block(lines, "demand", "structure_timeframes", ["M15", "H1"])
  lines = edit_block(lines, "flip_zone", "invalidation_buffer_atr", 1.0)
  edited = "\n".join(lines)
  assert "      maximum_zone_touches: 3" in edited and "      structure_timeframes: [M15, H1]" in edited and "      invalidation_buffer_atr: 1.0" in edited
  assert block_range(text.split("\n"), "demand") == (2, 7) and block_range(text.split("\n"), "fvg")[0] == 7
  # a real configuration: only the zone strategies stay enabled, the edit lands in both mirrors, the repository file is untouched
  import tempfile

  before = (ROOT / "config" / "analysis.yml").read_bytes()
  with tempfile.TemporaryDirectory() as tmp:
    path = variant_config(ROOT / "config", Path(tmp) / "c", {"demand": {"maximum_zone_touches": 3}, "supply": {"maximum_zone_touches": 3}})
    assert path.name == "apexvoid.yml" and path.is_file()
    swept = (path.parent / "analysis.yml").read_text(encoding="utf-8").split("\n")
    enabled = []
    for name in ("demand", "supply", "flip_zone", "fvg", "key_level", "order_block", "ifvg", "crt"):
      start, end = block_range(swept, name)
      enabled.append((name, any(line == "      enabled: true" for line in swept[start:end])))
    assert enabled == [("demand", True), ("supply", True), ("flip_zone", True), ("fvg", False), ("key_level", False), ("order_block", False), ("ifvg", False), ("crt", False)], enabled
    assert "      maximum_zone_touches: 3" in swept[block_range(swept, "demand")[0]:block_range(swept, "demand")[1]]
  assert (ROOT / "config" / "analysis.yml").read_bytes() == before
  # the summary: bootstrap interval and counts
  rows = [{"strategy": "demand", "filled": True, "r": 1.0}] * 6 + [{"strategy": "demand", "filled": True, "r": -1.0}] * 4 + [{"strategy": "demand", "filled": False, "r": None}, {"strategy": "supply", "filled": True, "r": 5.0}]
  s = summary(rows, ("demand",))
  assert (s["setups"], s["fills"], s["win"], s["net_r"], s["exp"]) == (11, 10, 60.0, 2.0, 0.2) and s["lo"] < 0.2 < s["hi"]
  assert summary(rows[:2], ("demand",))["lo"] is None
  print("selftest ok")


if __name__ == "__main__":
  main()
