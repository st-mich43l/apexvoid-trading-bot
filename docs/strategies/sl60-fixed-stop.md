# SL60: every standard XAU Auto Algo trade has a 60-pip stop, the entry moves to fit it

Owner rule (17 Dec 2026): quality over quantity. A standard (non-scalp) XAU trade has a stop of **exactly 60 pips** from its first entry. Structure sets where the stop sits;
when structure needs a wider stop the bot does **not** refuse and does **not** compress the stop: it recalculates the entry so that the stop is 60 pips from it. An entry that is
never reached simply expires.

It replaces RC-1 (`docs/strategies/rc1-risk-capped-entry.md`: stop at most 50 pips, the *zone* cut to fit) and the Analysis Engine's refusal of wide XAU stops
(`risk_exceeds_execution_envelope` / `stop_beyond_cap`, the PR-E1 band cut). Both held the stop and threw the setup away; SL60 holds the stop and moves the entry.

## What each side does

**Analysis Engine (Go).** For a standard XAU setup it no longer refuses a structural stop wider than the envelope and no longer cuts the entry band to fit it
(`stop_envelope.refuse_wide: false`; the detectors get no `execution_stop_max_pips` and no `deep_entry_minimum_width_pips`). It publishes the structure as structure gives it:

* **S**, the structural invalidation, never moved toward price;
* **L**, the structural level: the structure block's far edge (`structure.low` for a BUY, `structure.high` for a SELL). Round Number and Asia Range publish no structure block, so
  their L is the far edge of their entry zone. Per strategy: supply, demand, order_block, fvg, ifvg, confluence_zone, crt, break_retest, key_level, flip_zone, shock_retest and
  htf_swing publish a structure block; trendline is one price (see below).

Every FX pair, the scalp lane (Range Scalp, Impulse Retrace Scalp, Impulse Pullback, Momentum Chase) and the HTF swing keep every reason code and every threshold byte for byte.
The published 50-70 envelope stays on the opportunity as a hint (`go_stop_envelope_*`); the Algo Bot no longer narrows to it.

**Algo Bot (Python), `execution.entry_risk` (XAU `mode: enforce`).** `risk_capped_entry.refine_entry_zone` reads S, L and Go's entry zone:

| case | condition (BUY; SELL mirrored) | what the plan is |
|---|---|---|
| a | Go's shallow edge Z1 is within 60 pips of S | Go's zone is kept; the stop moves **out** to `Z1 - 60` pips, never in. Ladder Z1 / -10 / -20 pips, risk leg 15 pips from the stop. |
| b | Z1 is more than 60 pips from S | the ladder is recalculated at `S+60 / S+50 / S+40`, the risk leg at `S+15`, **deeper than Go's zone**. Published, never refused for width. |
| c | the recalculated E1 (`S+60`) would sit below L | refused `noise_exceeds_fixed_stop`, counted, S / L / the buffer in pips logged. A structure whose own noise buffer is wider than 60 pips cannot be traded with a 60-pip stop. |
| d | E1 is already behind price at publication (BUY: ask below E3) | today's handling, unchanged: a market fill inside the ladder, or `price_through_entry`. |

The one-price Trendline cannot be recalculated; it is checked against the fixed stop and refused `risk_capped_entry_zone_unavailable` when its stop is wider (open decision, see the PR).

The entry is always the full three-leg ladder 60 / 20 / 20, one price step apart. The plan declares `entry.max_stop_distance` = 6.0 so the executor refuses a leg past the stop.
`entry.legs`, the stop and the risk leg are validated again at publication (`_enforce_entry_risk`), over what actually reaches the broker.

### Config

```yaml
execution:
  entry_risk:            # XAU pack: mode enforce; the default block (and every FX pair) stays off
    mode: enforce
    fixed_stop_pips: 60          # a whole number; maximum_stop_pips is REFUSED at load (no alias)
    leg_offsets_pips: [60, 50, 40]
    risk_leg_offset_pips: 15
    allow_entry_beyond_zone: true
    minimum_entry_zone_width_pips: 0
```

Validated fail-closed at load (`parse_entry_risk`, `_validate_entry_risk_geometry`): offsets strictly decreasing and the first equal to `fixed_stop_pips`; the risk leg nearer the stop
than the last leg; the ladder step the planner uses and the `reaction_risk_leg` distance equal what is declared. The key works per symbol; it ships on XAU only.

`instruments.yml`: `stop_envelope.refuse_wide: false` for XAU (key absent = true: refuse, today's behaviour for every FX pair); `deep_entry_minimum_width_pips` removed for XAU.

### Targets and size

Targets stay dynamic: target k sits at `E1 +/- k x 60` pips, four levels where the structure can hold them, otherwise two (count rule, close ratios 0.4/0.2/0.2/0.2 and 0.5/0.5: unchanged).
The rule lives in `execution_policy` (`targeting.target_r_multiples`, `room_reduced_target_r_multiples`, `_room_reduced_ladder`, `_fixed_target_geometry`) and in the executor
(`VolumePlanner.PlanTargetShare`, `PlanPartialCloseVolume`); the R unit follows the plan's entry-to-stop distance, so SL60 only changes the unit to 60 pips. Break-even after the first
target as today. Size: 2% of equity at the 60-pip stop from E1 (the risk leg's own loss is taken out of the ladder's share), GATE1's multiplier on top.

### Hard expiry of every leg

`entry.expires_at = min(plan expiry, close of the confirmation bar + F1 max_minutes (60))` (F1, `reaction_freshness`); `cancel_on_expiry` is always true. The executor
(`TradePlanRuntime.HasExpiredWithRestingEntries`) cancels every unfilled leg at that second; a partly filled ladder cancels only its unfilled legs and keeps managing the filled ones;
the Analysis Engine's invalidation (`opportunity_invalidated`) cancels all unfilled legs at once; after a restart the next poll does the same. The 90 s restore grace only ever applies
to a pending `market_watch` plan, which a standard XAU ladder (`limit_ladder`, `market_with_limit_scale`) never is. Pinned by `ctrader-engine/tests/EntryExpiryRuntimeTests.cs`.

### Measurement

| name | where | meaning |
|---|---|---|
| `sl60_geometry{strategy,case}` | `auto_trade:metrics:XAU` | one per evaluated plan: `a`, `b`, `c` (refused), `d` (quote already inside or through the ladder) |
| `noise_exceeds_fixed_stop{strategy}` | same | case c refusals; the log line carries S, L, the buffer and the fixed stop |
| `entry_wait_seconds` | `auto_trade:metrics:XAU:entry_wait_seconds` (`strategy=..:count`, `:sum`) and a log line | publication to the first fill |
| `entry_expired_unfilled{strategy,case}` | same hash family | `plan_expired` for a plan with nothing filled |
| `late_fill{strategy}` | same, WARNING log | any leg filled more than `max_minutes` after its confirmation bar closed: must stay 0 |

The plan snapshot (`auto_trade_plan_snapshots.admission`) carries `sl60_case`, `structural_stop_price`, `level_price`, `noise_buffer_pips`, `entry_shift_beyond_zone_pips`,
`fixed_stop_pips`. The trade card does not print a risk, tier or brake line (removed by #946; not added back).

### Rollback

`entry_risk.mode: "off"` for XAU in `config/instruments.yml` returns the Algo Bot to its planner without a fixed stop; `stop_envelope.refuse_wide: true` plus
`deep_entry_minimum_width_pips: 30.0` returns the Analysis Engine to refusing wide stops and cutting the band. Both are config-only; the two services deploy together.

### Replay

`algo-bot/scripts/sl60_replay.py` runs the Algo Bot planner over the Analysis Engine's published envelopes and the capture's own M5 bars (no look-ahead, F1 window, hard entry expiry)
and compares two trees; see the PR for the numbers.

## PR-Q2b: case a is refused on XAU (22 Dec 2026)

`execution.entry_risk.case_a` (`trade` by default, `refuse` in the XAU pack) decides what happens when Go's zone shallow edge is within 60 pips of the structural stop S. `trade` is
the rule above (the stop moves out to 60 pips from the shallow entry). `refuse` rejects the plan as `case_a_refused`: it is a planning refusal like `noise_exceeds_fixed_stop`,
counted by the gate, and nothing is placed. Case b and c, a live quote inside or through the ladder, other symbols, the scalp and HTF swing lanes and manual `/algo` do not read the key.

Why: in the 1 Sep to 18 Dec 2026 replay of the 13 standard XAU strategies, case a was 52 of 424 entries at -0.23R (90% CI -0.44 to -0.02), case b 372 entries at +0.05R. Of the four
geometries tested (G1 keep the structural stop in case a, G2 refuse case a, G3 one entry at E1, G4 one entry at E2) only G2 met the rule fixed beforehand: pooled difference to
today +0.03R, CI -0.00 to +0.07, same sign in both halves, +0.03R counted once per thesis. G1, G3 and G4 did not (-0.00R, -0.07R, -0.04R).

Observability: `sl60_case` and `geometry_variant` (`g2` with the key, `v0` without) in the plan snapshot admission; counter `xau_geometry{case,variant}` (also counts the refused
case a); `/recon` prints, once 30 plans admitted under `g2` have settled and the first is 21 days old, the live mean R of each case next to `execution.geometry_baseline` (the replay
row, report only, never gates anything).

Rollback: delete `case_a: refuse` from the XAU `entry_risk` in `config/instruments.yml` (and `geometry_baseline` from `config/execution.yml` if the report is not wanted). Algo Bot only.

## PR-SL60b: case b has limits (23 Dec 2026)

Case b moved the ladder to `S+60 / 50 / 40` with no distance limit. When Go's structural stop S is far (the zone plus the strategy's noise buffer), E1 landed hundreds of pips from price: on 22-23 Dec
four XAU Demand plans rested at 3570.5-3572.5 with the quote near 3593-3598 (shifts of 216 to 220 pips), waited their 60-minute entry window and expired, each with a SETUP FORMING card. Three keys of
`execution.entry_risk` (XAU pack; a missing key is no limit, other symbols and lanes do not read them):

| key | XAU | what it does |
|---|---|---|
| `case_b_max_shift_pips` | 60 | shift = distance from Go's zone shallow edge to the recalculated E1. Beyond it the setup is refused `case_b_shift_too_far`: no plan, no card. Counter `case_b_shift_too_far{strategy}`; the log line carries S, Go's zone, the shift and the limit. |
| `max_entry_distance_atr` | 1.5 | case b only. E1 farther than this many ATRs (`technical_context.atr`, the ATR of the timeframe that saw the setup, M5 for the M5-observed zones) **behind the executable quote at publish** is refused `entry_too_far_from_price`. A quote already at or through E1 is case d and is not judged here. |
| `forming_card_max_distance_atr` | 1.0 | a plan whose first leg is farther than this behind the quote is published without its Telegram root card; the fill creates it (delivery's missing-root recovery) and an unfilled plan expires without a message. Counter `forming_card_deferred`; `forming_card_distance_atr` and `forming_card_deferred` are in the snapshot admission. |

Both refusals are planning refusals (`RISK_REJECTION_CODES`): the builder rejects them, the worker releases the thesis claim and the entry-corridor reservation, and the setup ends. They happen before the same-direction
group slot is reserved, so a refused plan holds nothing.

**What a resting plan holds** (checked in the code and on the 13 live plans of 17-23 Dec that waited and never filled): the thesis claim (24 h TTL, released at the end of the F1 entry window by
`release_thesis_after_unfilled_expiry`), the entry-corridor reservation (45 minutes, TTL), the pending exposure the executor reports (it blocks an opposite XAU position within 150 pips and a same-direction add
until it ends) and the group slot. All of them end with the entry window (at most 60 minutes under F1), so nothing is held beyond it; no new release code was needed. The 13 plans rested 593 minutes in total, the 8 with a
shift beyond 60 pips 328 minutes (5.5 hours, 17-23 Dec); 18 same-direction XAU opportunities were published while an unfilled plan rested, none became a plan (the reasons are not recoverable: the bot's
container log starts at the 06:06 restart of 23 Dec).

**Replay, 1 Sep - 18 Dec 2026** (13 standard XAU strategies, the Q2b V0 plan rows, `algo-bot/scripts/sl60_replay.py`'s M1 fill model): 569 case b plans by shift bucket.

| shift (pips) | plans | fills | fill rate | mean R of fills | 90% CI | median wait to fill |
|---|---|---|---|---|---|---|
| 0-30 | 196 | 176 | 90% | -0.01 | [-0.18, +0.16] | 0 min |
| 30-60 | 187 | 131 | 70% | +0.17 | [-0.01, +0.35] | 4 min |
| 60+ | 186 | 65 | 35% | -0.03 | [-0.23, +0.18] | 12 min |

The rule fixed beforehand (keep 30 unless the 30-60 bucket has >= 20 fills and mean R >= the 0-30 bucket's, then 60) gives **60**: 131 fills at +0.17R against -0.01R. The evidence is weak: the 30-60 edge is in the
first half (1 Sep - 24 Oct: +0.38R on 64 fills; 25 Oct - 18 Dec: -0.03R on 67), and counted once per thesis it is +0.17R on 131. Changing the key to 30 is one line. The 1.5 ATR distance gate alone would have cut
2, 9 and 99 plans of the three buckets (13 fills of the 60+ bucket at -0.17R, 5 of the 30-60 bucket at 0.00R); with both limits 372 of the 569 plans stay, 301 fills at +0.07R (without them 372 fills at +0.05R).
The quote and ATR of the distance gate are estimated in the replay (M1 close, M5 ATR(14) at the plan time).

Rollback: delete the three keys from the XAU `entry_risk` in `config/instruments.yml`. Algo Bot only.
