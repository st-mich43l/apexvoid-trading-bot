# Confirmed entry (PR-Q2)

A strategy × symbol listed in `execution.confirmed_entry` (`config/execution.yml`) no longer enters when price touches the published zone. It enters only after a lower-timeframe
change of character (CHoCH) out of that zone. Go publishes exactly as before; only execution changes. Code: `algo-bot/app/autotrade/confirmed_entry.py`.

**No row is listed today**: every strategy × symbol trades as before. The mechanism stays so that a row can be added when a replay supports it. The PR-Q2 replay (1 Sep - 18 Dec
2026, 13 standard strategies, five symbols) found none: Break & Retest on EURUSD passed on entries (+0.54R) but not once per thesis (+0.29R, lower bound −0.16R), and on XAU the CHoCH
entry was worse than the touch (−0.27R).

## The rule (BUY; SELL mirrors)

| Step | Condition | Otherwise |
|---|---|---|
| Tap | a closed bar of the setup's structure frame trades into the published band, closing within `reaction_freshness.max_minutes` (60) of the confirmation | `expired_no_tap` |
| CHoCH | a lower-timeframe bar (M1 for M5/M15 setups, M5 for H1) closes above the latest swing high (pivot 2/2) formed since the tap, body ≥ 0.6 of its range | waits up to 60 minutes from the tap, then `expired_no_ltf_choch` |
| Reaction | R_L, the lowest lower-timeframe low since the tap, is inside the band (a level strategy: not beyond its invalidation) | `reaction_outside_setup` |
| Invalidation | no lower-timeframe close beyond the published invalidation before the CHoCH | `setup_failed` |
| Stop fits | one market order, if S_ltf = R_L − noise buffer is within the symbol's stop: XAU the fixed 60 pips, FX the stop envelope (at least its minimum) | `choch_reaction_too_wide` |

The noise buffer is the strategy's `invalidation_buffer_atr` (or `stop_buffer_atr`) on the lower timeframe's ATR, never below the symbol's calibrated spread. The order is one
market order: no ladder, no risk leg. Targets are the usual R multiples of the stop. The trade card says `Confirmation: LTF CHoCH M1`.

The 60-minute tap window applies on FX too, where `reaction_freshness` is otherwise off: a `v2` setup does not wait for a retest as long as a `v0` one.

## How a row gets there

A replay of 1 September to 18 December 2026 compares each strategy × symbol against what runs today (`v0`) on the same setups and execution model. A row is added only when all
hold: at least 20 entries; mean R above `v0` with the 90% day-bootstrap lower bound of the difference above −0.05R; the difference positive in both halves. The config comment
of each row records its numbers. The execution model failed its absolute hold-out, so only differences between variants are read.

## Watching it

- Metrics: `confirmed_entry{strategy,symbol,variant,outcome}` and `entry_wait_seconds`; the plan snapshot keeps the tap, the broken swing, R_L and the buffer (`ce_*`).
- `/recon`: after 20 settled live trades and three weeks, the live mean R beside the replay's `v0` mean. It reports only; nothing switches off by itself.
- Rollback: remove the row from `execution.confirmed_entry` and deploy the Algo Bot.
