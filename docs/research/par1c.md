# PAR1c: the broker's deals, one calibrated execution model, Python against Go

## Conclusions (16 Dec)

1. **The calibrated model fails the hold-out.** Same win/loss 73% (needs 85%); simulated -7.0R against the broker's +16.5R. All 12 settings fail (69-74%),
   so it is not the choice of constants. It is no better than the first-touch simulation it replaces.
2. **The gap is both the replay and the fill/exit model.** The replay published 713 plans where live sent 234 and reproduces 118 of them (50%). Fed with the
   broker's own send time, legs and stop, the model reaches 85% same win/loss but still +8.0R against +16.5R.
3. **Python against Go on September bars cannot be concluded.** Under the shared model Go is +33.3R ahead over the month (Python -35.8R on 667 trades,
   Go -2.5R on 222: -0.05R and -0.01R a trade), and behind in the week of 7 Sep. The replayed Python is not the Python that traded: the account made +36.0R.
4. **Measured on the broker, no model:** Go live, 29 Sep - 11 Dec, XAU 528 plans, 45% wins, -$3,234 (gross -$2,700, commission and swap -$455) although
   its pips sum to +2,059: losing plans carried more volume on average (1,540 cTrader units) than winning ones (1,165). FX 903 plans, -$1,379.
5. **The books' pips are not results** (section 7): XAU +14,669 recorded against +2,059 at the broker. The money ACC1 settles matches (25 of 25).

## Proposed fixes (not implemented)

- A. Calibrate the executor model on **Go live plans since 23 Oct**, where `auto_trade_plan_snapshots` holds each plan as sent. No replay is involved, so the
  model is judged alone, against the same broker deals and the same pass criteria.
- B. Stop using the offline Python replay to rank Python against Go. Making it faithful needs exposure fences and the commit deployed on each day.
- C. Books: record volume-weighted pips from the broker's deals. GATE1 should read settled `net_usd`, never `result_pips`.
- D. Settle the Go lane for 29 Sep - 11 Dec. `settle_history.py` rewrites production books, so it is the owner's decision.
- E. Analyse why losing Go plans carry more volume (deeper legs filling on the way to the stop is the likely reason, not yet checked).

Accounts in the deals file: 1. moneyDigits found (rows): {2: 24917}. Export range 2026-08-25 → 2026-12-16.

- broker deals and orders (not in the repository): `deals.json` sha256 `1f2890491336113a…`
- M1 bars: `xau.json` sha256 `0e7f09aae41a0107…`
- Go plans: `go-plans.jsonl` sha256 `e2efc8796263b848…`
- books: `books.json` sha256 `2c48cff6fdcafea8…`
- Python replay 2026-09-01..2026-09-04: `week-a.json` sha256 `db763dd77ef01d7a…`
- Python replay 2026-09-07..2026-09-11: `week-b.json` sha256 `ccdfe5bf89204bce…`
- Python replay 2026-09-14..2026-09-18: `week-c.json` sha256 `add277534521d8f1…`
- Python replay 2026-09-21..2026-09-25: `python2.json` sha256 `a7b52b904966db4e…`
- Python replay 2026-09-28..2026-09-30: `week-e.json` sha256 `26bbd13b22c58a1e…`

## 1. 17 September

425 XAU closes on 17 Sep that are not the bot's, net $-250,185.49.

- Account: the same one (every row of the file is one account id).
- Ids: client order ids start with {'ctm': 425}; the bot's start with `v8:` or `av-manual:`.
- Sides: {'SELL': 425}; opened 11:51:07–12:01:37 UTC.
- Volume units (cents of an ounce): 200,000 ×206, 600 ×164, 300 ×14. 200,000 = 2,000 oz = 20 lots; the bot's largest XAU close in the export is 0.38 lot.
- Money scale: price move × volume/100 agrees with the broker's money (less commission) on 425 of 425 closes, so this is not a moneyDigits or volume-unit reading error.
- Cash movements that day (balance changes no deal explains): 11:54:46 +3,000; 11:55:40 +1,000,000; 12:03:04 +99,999,999; 12:04:16 -199,998; 12:18:09 -100,552,292.
- Bot auto/Go positions opened inside that window: 0.
- Balance chain over the whole export: 16 cash movements, unexplained residual $0.61.

Reading: orders that are not the bot's, placed while the balance was raised by $101,002,999 and then lowered by $100,752,290. The money figures are correct as the broker booked them, but they are no strategy and no bot lane, so no lane total includes them.

## 2. What the account did (broker deals), by lane

A plan is all its legs (for /algo, one signal), dated by its last close; the trading day ends 21:00 UTC. R needs the plan's stop, which only the v8 orders carry.

### Auto XAU

| trading days | plans | win | pips | R | $ |
|---|---|---|---|---|---|
| 1-4 Sep | 78 | 53% | +468.3 | +15.6 | +416.35 |
| 7-11 Sep | 37 | 49% | -440.4 | -4.7 | -610.07 |
| 14-18 Sep | 43 | 40% | -167.1 | -3.1 | -598.76 |
| 21-25 Sep | 73 | 53% | +1,193.9 | +18.4 | +993.04 |
| 28-30 Sep | 3 | 100% | +473.2 | +9.6 | +650.47 |
| **September** | 234 | 50% | +1,527.9 | +36.0 | +851.03 |
| September without 24 Sep | 208 | 49% | +801.8 | +22.1 | -20.80 |

### Auto FX

| trading days | plans | win | pips | R | $ |
|---|---|---|---|---|---|
| 1-4 Sep | 40 | 38% | -77.9 | -4.4 | -217.50 |
| 7-11 Sep | 51 | 49% | -43.8 | -3.0 | -151.30 |
| 14-18 Sep | 44 | 45% | -57.0 | -0.8 | -202.66 |
| 21-25 Sep | 84 | 45% | -114.6 | -10.5 | -252.59 |
| 28-30 Sep | 8 | 62% | +4.9 | +0.7 | +8.36 |
| **September** | 227 | 45% | -288.2 | -18.0 | -815.69 |
| September without 24 Sep | 203 | 47% | -180.8 | -7.1 | -619.77 |

### /algo (manual signals, XAU)

| trading days | plans | win | pips | R | $ |
|---|---|---|---|---|---|
| 1-4 Sep | 28 | 50% | +644.7 | — | +488.20 |
| 7-11 Sep | 46 | 52% | +882.9 | — | +551.32 |
| 14-18 Sep | 59 | 36% | +465.9 | — | +492.95 |
| 21-25 Sep | 3 | 67% | -7.9 | — | -42.27 |
| 28-30 Sep | 0 | — | +0.0 | — | +0.00 |
| **September** | 136 | 45% | +1,985.6 | — | +1,490.20 |
| September without 24 Sep | 136 | 45% | +1,985.6 | — | +1,490.20 |

## 3. Calibrating the execution model

| window | model | matched plans | filled in sim | same win/loss | live R | sim R | sim − live |
|---|---|---|---|---|---|---|---|
| calibration 1–18 Sep | before (first touch of the band) | 56 | 51 | 34 (61%) | -3.2 | +8.9 | +12.2 |
| calibration 1–18 Sep | after (executor model) | 56 | 51 | 36 (64%) | -3.2 | +8.3 | +11.5 |
| hold-out 21–30 Sep | before (first touch of the band) | 62 | 59 | 44 (71%) | +16.5 | +0.7 | -15.8 |
| hold-out 21–30 Sep | after (executor model) | 62 | 56 | 45 (73%) | +16.5 | -7.0 | -23.4 |

**Hold-out: same win/loss 73% (needs ≥ 85%), |sim − live| 23.4R (needs ≤ 3.0R): FAIL.**
The model does not reproduce the broker well enough for an absolute reading. Python against Go below is a relative comparison under one shared model, not a forecast of what either would have earned.

Chosen on the calibration window only: spread=0.4, delay=0, tp_first=False, risk_weight=0.333, risk_since=1789602731. Across the 12 settings tried there, same win/loss ran 32–36 of 56 and sim R +8.3 to +10.0.
Read from the orders, not tuned: RISK leg 0.33× the plan's volume, from 16 Sep.

## 4. Where the misses come from

**calibration** (56 matched plans, 20 misses)

| miss | n |
|---|---|
| entry: filled more than 10 pips or 10 minutes away | 11 |
| entry: the simulation never filled | 5 |
| exit: same entry, different exit | 2 |
| replayed plan: the live stop or legs give the live result | 2 |

Fed with what the broker actually received (send time, legs, stop; targets at the replay plan's R multiples): same win/loss 46/56 (82%), sim R -6.8 against live -3.2. What is left there is the fill and exit model itself.

| live exit | simulated exit | plans |
|---|---|---|
| stop | stop | 16 |
| tp_then_stop | tp_then_stop | 8 |
| all_targets | tp_then_stop | 7 |
| stop | tp_then_stop | 6 |
| tp_then_stop | stop | 4 |
| stop | all_targets | 4 |
| tp_then_stop | all_targets | 3 |
| all_targets | all_targets | 2 |
| all_targets | stop | 1 |

**hold-out** (62 matched plans, 17 misses)

| miss | n |
|---|---|
| entry: filled more than 10 pips or 10 minutes away | 11 |
| entry: the simulation never filled | 6 |

Fed with what the broker actually received (send time, legs, stop; targets at the replay plan's R multiples): same win/loss 53/62 (85%), sim R +8.0 against live +16.5. What is left there is the fill and exit model itself.

| live exit | simulated exit | plans |
|---|---|---|
| stop | stop | 25 |
| all_targets | all_targets | 12 |
| tp_then_stop | tp_then_stop | 7 |
| tp_then_stop | stop | 6 |
| all_targets | stop | 3 |
| stop | tp_then_stop | 2 |
| all_targets | tp_then_stop | 1 |

Exit names: `stop` = the broker's stop with no target booked; `tp_then_stop` = at least one target, then the (possibly moved) stop; `all_targets` = closed by targets; `closed_at_market` = market close at a loss (not a target).

## 5. Replay coverage of the live plans

118 of 234 live auto XAU plans are reproduced (50%: {'plan id': 86, 'time and price': 32}); 116 are missed. The replay published 713 plans, 595 of them with no live twin.

| strategy | reason | live plans | live R | live pips |
|---|---|---|---|---|
| unknown | not detected | 45 | +19.8 | +293.1 |
| Key Level | timing: replay plan in the band 30 min–6 h away | 19 | +0.1 | +68.1 |
| unknown | different band: replay plan within 30 min, elsewhere | 9 | +4.0 | +210.5 |
| Key Level | one replay plan for two live plans | 5 | -5.7 | -143.5 |
| Confluence Zone | detected (other id), not published | 5 | -1.6 | -96.5 |
| Supply Demand | timing: replay plan in the band 30 min–6 h away | 5 | -4.2 | -143.9 |
| iFVG | timing: replay plan in the band 30 min–6 h away | 4 | +1.4 | +32.6 |
| Supply Demand | detected (other id), not published | 3 | +1.5 | +37.6 |
| Session Level | timing: replay plan in the band 30 min–6 h away | 2 | +3.4 | -6.0 |
| Range Sweep Scalp | detected (other id), not published | 2 | -2.3 | -49.1 |
| Confluence Zone | timing: replay plan in the band 30 min–6 h away | 2 | -2.2 | -28.7 |
| Breakout Retest Scalp | detected (other id), not published | 2 | +2.3 | +67.0 |
| FVG | detected (other id), not published | 2 | +3.1 | +149.4 |
| Flip Zone | detected (other id), not published | 1 | +1.2 | +21.7 |
| Range Sweep Scalp | one replay plan for two live plans | 1 | -1.0 | -12.8 |
| iFVG | detected (other id), not published | 1 | -1.0 | -20.9 |
| Snap-Back | timing: replay plan in the band 30 min–6 h away | 1 | +1.3 | +39.7 |
| CRT | detected (same setup id), not published: entry_contract_satisfied | 1 | -1.0 | -74.7 |
| Key Level | detected (other id), not published | 1 | -1.0 | -58.4 |
| FVG | timing: replay plan in the band 30 min–6 h away | 1 | -1.0 | -45.4 |
| Key Level | detected (same setup id), not published: no reason logged | 1 | +4.0 | +210.6 |
| Key Level | detected (same setup id), not published: entry_contract_satisfied | 1 | +2.5 | +139.9 |
| Confluence Zone | one replay plan for two live plans | 1 | -1.1 | -20.4 |
| Flip Zone | timing: replay plan in the band 30 min–6 h away | 1 | +0.2 | +15.7 |

The broker does not record a plan's strategy and the books start on 29 Sep, so a strategy is only known through a replay object; `unknown` means there is none. Per-strategy ΔR cannot include the unknown ones.

## 6. Python against Go on the same bars, same model, 1–30 September

Live is what the broker did with the plans the September bot really sent; Python is the replay of commit 7a66207; Go is current master's plan path.
The Python replay runs week by week from Monday 00:00 UTC, so Go plans published on a Saturday or Sunday (5) are left out of both tables.

| trading days | live plans | live R | Python filled | Python win | Python R | Go filled | Go win | Go R | Go − Python |
|---|---|---|---|---|---|---|---|---|---|
| 1-4 Sep | 78 | +15.6 | 130 | 38% | -25.1 | 32 | 41% | -6.5 | +18.6 |
| 7-11 Sep | 37 | -4.7 | 157 | 50% | +13.4 | 49 | 39% | -5.5 | -18.9 |
| 14-18 Sep | 43 | -3.1 | 139 | 44% | -8.9 | 56 | 48% | +4.3 | +13.2 |
| 21-25 Sep | 74 | +21.5 | 139 | 47% | -4.4 | 52 | 58% | +6.8 | +11.2 |
| 28-30 Sep | 2 | +6.5 | 102 | 41% | -10.8 | 33 | 45% | -1.6 | +9.1 |
| **September** | 234 | +36.0 | 667 | 44% | -35.8 | 222 | 47% | -2.5 | +33.3 |
| September without 24 Sep | 210 | +26.2 | 621 | 44% | -38.1 | 212 | 46% | -2.9 | +35.2 |

Per strategy, September (simulated R):

| strategy | Python trades | Python R | Go trades | Go R | Go − Python | without 24 Sep |
|---|---|---|---|---|---|---|
| range_scalp | 15 | +9.0 | 41 | -9.8 | -18.8 | -16.5 |
| round_number | 0 | +0.0 | 33 | -9.8 | -9.8 | -10.6 |
| break_retest | 0 | +0.0 | 3 | -3.0 | -3.0 | -3.0 |
| confluence_zone | 67 | +2.8 | 0 | +0.0 | -2.8 | -2.2 |
| impulse_pullback | 6 | +0.7 | 4 | -1.4 | -2.1 | -0.3 |
| shock_retest | 0 | +0.0 | 3 | -1.1 | -1.1 | -1.1 |
| crt | 7 | -1.5 | 4 | -2.5 | -1.0 | -1.0 |
| asia_range | 0 | +0.0 | 1 | -1.0 | -1.0 | -1.0 |
| impulse_retrace | 0 | +0.0 | 1 | -1.0 | -1.0 | -1.0 |
| no_go:snap_back | 3 | -0.1 | 0 | +0.0 | +0.1 | -0.9 |
| supply | 53 | -0.5 | 14 | +1.1 | +1.5 | +0.1 |
| no_go:session_level | 25 | -2.6 | 0 | +0.0 | +2.6 | +2.0 |
| no_go:fade_scalp | 3 | -3.0 | 0 | +0.0 | +3.0 | +3.0 |
| trendline | 0 | +0.0 | 6 | +3.2 | +3.2 | +3.2 |
| key_level | 278 | -1.9 | 21 | +2.9 | +4.8 | +3.5 |
| demand | 34 | -4.5 | 18 | +1.2 | +5.7 | +2.3 |
| flip_zone | 17 | -6.2 | 6 | -0.1 | +6.2 | +8.2 |
| fvg | 28 | -3.9 | 21 | +4.6 | +8.5 | +8.7 |
| no_go:breakout_retest_scalp | 62 | -11.7 | 0 | +0.0 | +11.7 | +13.9 |
| order_block | 3 | -1.6 | 17 | +10.6 | +12.2 | +12.2 |
| ifvg | 66 | -10.7 | 29 | +3.7 | +14.5 | +15.7 |

## 7. The Go lane in production, 29 September – 11 December: broker against books

Books are `auto_trade_results.result_pips` (and `net_usd` where `exit_source='broker_deal'`); a plan is matched by its plan id.

**Go lane, XAU**

| week of | broker plans | win | broker pips | broker $ | books plans | books pips | in both | books − broker pips (both) | win/loss disagree | books settled |
|---|---|---|---|---|---|---|---|---|---|---|
| 28 Sep | 41 | 37% | -213.4 | -2,230 | 40 | +436.0 | 40 | +589.2 | 0 | 0 |
| 05 Oct | 81 | 38% | -22.5 | +186 | 81 | +1,442.0 | 81 | +1,464.5 | 0 | 0 |
| 12 Oct | 84 | 40% | -365.7 | -1,216 | 84 | +1,079.0 | 84 | +1,444.7 | 0 | 0 |
| 19 Oct | 53 | 45% | +786.6 | +470 | 53 | +2,681.0 | 53 | +1,894.4 | 0 | 0 |
| 26 Oct | 39 | 46% | +117.1 | -353 | 39 | +1,318.0 | 39 | +1,200.9 | 0 | 0 |
| 02 Nov | 27 | 52% | +122.9 | -168 | 27 | +953.0 | 27 | +830.1 | 0 | 0 |
| 09 Nov | 41 | 49% | +476.2 | +389 | 41 | +1,408.0 | 41 | +931.8 | 0 | 0 |
| 16 Nov | 40 | 50% | -136.9 | -385 | 40 | +834.0 | 40 | +970.9 | 1 | 0 |
| 23 Nov | 42 | 57% | +441.3 | +29 | 42 | +1,471.0 | 42 | +1,029.7 | 0 | 0 |
| 30 Nov | 36 | 44% | +442.6 | +55 | 36 | +1,598.0 | 36 | +1,155.4 | 0 | 0 |
| 07 Dec | 44 | 43% | +410.9 | -11 | 44 | +1,449.0 | 44 | +1,038.1 | 0 | 0 |
| **total** | 528 | 45% | +2,059.1 | -3,234 | 527 | +14,669.0 | 527 | +12,549.8 | 1 | 0 |

**Go lane, FX**

| week of | broker plans | win | broker pips | broker $ | books plans | books pips | in both | books − broker pips (both) | win/loss disagree | books settled |
|---|---|---|---|---|---|---|---|---|---|---|
| 28 Sep | 41 | 44% | -109.5 | -247 | 39 | +132.0 | 39 | +223.7 | 1 | 0 |
| 05 Oct | 155 | 53% | +274.1 | +24 | 153 | +986.0 | 153 | +677.7 | 0 | 0 |
| 12 Oct | 119 | 39% | -395.1 | -513 | 119 | +47.0 | 119 | +442.1 | 1 | 0 |
| 19 Oct | 75 | 48% | +5.9 | -116 | 75 | +340.0 | 75 | +334.1 | 0 | 0 |
| 26 Oct | 78 | 60% | +163.5 | +222 | 76 | +576.0 | 76 | +415.3 | 0 | 0 |
| 02 Nov | 87 | 41% | -228.8 | -458 | 87 | +86.0 | 87 | +314.8 | 0 | 0 |
| 09 Nov | 63 | 38% | -198.6 | -371 | 63 | +40.0 | 63 | +238.6 | 0 | 0 |
| 16 Nov | 81 | 53% | +30.6 | +14 | 81 | +421.0 | 81 | +390.4 | 0 | 0 |
| 23 Nov | 79 | 54% | +79.7 | +31 | 78 | +420.0 | 78 | +363.1 | 0 | 0 |
| 30 Nov | 64 | 55% | +61.7 | +61 | 64 | +371.0 | 64 | +309.3 | 0 | 0 |
| 07 Dec | 61 | 54% | +22.3 | -26 | 61 | +343.0 | 61 | +320.7 | 0 | 0 |
| **total** | 903 | 49% | -294.3 | -1,379 | 896 | +3,762.0 | 896 | +4,029.8 | 2 | 0 |


- Of 236 winning XAU Go plans in the books, 142 record (±3 pips) the **furthest single close** of the plan and 24 the volume-weighted result. The books' pips measure how far the best piece ran, not what the position earned.
- Rows settled from broker deals (ACC1, any date in the export): 25 plans, 25 agree with the broker's money to $0.05 (books +50.17, broker +50.17).
