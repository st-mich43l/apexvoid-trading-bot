# F1: a confirmed reaction is executable for 60 minutes

A zone strategy confirms its reaction once, on a closed bar, and the opportunity then lives up to 24 hours. While `execution.reaction_freshness.mode` is
`enforce` (the XAU pack; every other instrument is off), a standard XAU Auto Algo setup may be **entered** only until `max_minutes` (60) after the close of its
confirmation bar. Algo Bot and configuration only; the Analysis Engine and the executor are unchanged.

## Rule

- `confirmation_age = now - close of the confirmation bar`. Bar times on a match are open times, so the close is `confirmation_bar_ts` (fallback `issued_at`) plus
  one bar of the match's timeframe. At most `max_minutes` is executable.
- A setup still waiting (outside its zone, or inside it and not yet published) expires `reaction_stale`; the card shows `PLAN EXPIRED · reaction stale (N min)`.
- A published plan has `entry.expires_at = min(plan expiry, confirmation close + max_minutes)`. The executor withdraws unfilled legs then; filled legs keep their stop
  and targets. The plan's own `expires_at` (its storage lifetime) is unchanged. A window already over at publish time is refused `reaction_stale`.
- A capped plan that lapses with nothing filled releases its thesis claim, so a later confirmation at the same structure can trade.
- Exempt: M1 scalps and Range Scalp, one-price Trendline plans (they keep `execution_valid_until`), FX, Manual `/algo`.
- One executor behaviour is untouched and can outlast the window: after a restart, a pending `market_watch` plan gets its single recovery grace.

## Evidence recorded

- Counter `reaction_freshness_expired{strategy,stage=waiting|publish}`.
- Plan snapshot `admission`: `confirmation_age_seconds_at_publish`, `reaction_freshness_max_minutes`.
- `auto_trade_fills`: `confirmation_age_seconds_at_fill` and `approach_body_atr` (body of the last closed M5 bar before the fill in M5 ATR(14), positive against
  the trade), stamped once at the first fill of every standard XAU plan, whatever the mode. Nothing reads them back.

## What the history says (25 Nov - 9 Dec 2026, standard XAU, first fill)

| Age at fill | Trades | Wins | Net R | Estimated money |
|---|---|---|---|---|
| up to 60 min | 58 | 31 | +21.81 | +$560 |
| over 60 min (F1 prevents) | 17 | 4 | +0.58 | -$48 |
| over 60 min without the 4 Dec +7.26R trade | 16 | 3 | -6.67 | -$381 |

| Period | up to 60 min | over 60 min |
|---|---|---|
| 25 Nov - 2 Dec | 31 trades, +9.20R | 6 trades, -2.31R |
| 3 - 9 Dec | 27 trades, +12.61R | 11 trades, +2.89R |

Read this plainly:

- The 60-minute boundary was chosen **after** looking at these trades. It is a hypothesis, not a validated rule.
- In R, the prevented trades netted about zero (+0.58R). The case rests on the low win rate (4 of 17) and on two large winners (+7.26R, +4.59R) being rare.
- The money figures are estimates (realised pips x filled volume), not the broker statement.
- The KL11 study in November found the wait did not separate Key Level outcomes.
- 6 of the 17 prevented trades had at least one later confirmation of the same thesis, which can now trade instead. What those would have returned is not measured.
- Later legs of a fresh plan that would have filled after 60 minutes are now withdrawn; the history holds one fill row per plan, so this effect is not measured.

## Does the Analysis Engine confirm the same structure again?

Yes by construction for every zone strategy: the setup key includes the confirmation time, so a later confirmation is a new opportunity (the Algo Bot thesis stays
the structure's). Observed in the XAU opportunities from 23 Nov (theses with two or more confirmations):

| Strategy | Observed |
|---|---|
| key_level | 18 of 50 |
| demand / supply | 7 of 20 / 6 of 13 |
| fvg | 5 of 36 |
| order_block | 3 of 16 |
| ifvg | 1 of 23 |
| confluence_zone | 1 of 15 |
| flip_zone | none of 2 |
| crt | no XAU opportunity; its key is anchor + sweep + confirmation, so a repeat needs a new sweep |

## Not built

An approach-momentum gate (skip a fill when price enters the zone on a displacement bar against the trade). There is no measurement that fresh fills on displacement
lose; decide from `approach_body_atr` after about 60 fills.

## Re-check and rollback

At about 60 standard XAU trades after deploy, compare net R per trade with the up-to-60-minute bucket above (+0.38R). Roll back if it is worse in both halves.
Rollback: XAU `execution.reaction_freshness.mode: "off"` (plans and lifecycle are then identical to before). The new columns stay and keep filling.
