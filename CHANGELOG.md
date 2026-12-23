<!-- Every PR with behavior, config, deployment, or operator-facing changes
must add a concise entry under Unreleased. -->

# Changelog

All notable changes to ApexVoid Trading Bot are documented in this file.

The project deploys from `master` without tagged releases. Add new entries to
`Unreleased` in the same pull request as the code change, then move them into a
dated section after deployment.


## Unreleased

- **PR-SL60b: SL60 case b has limits (owner, 23 Dec 2026; Algo Bot + config; deploy the Algo Bot).** Three new keys in the XAU `execution.entry_risk`: `case_b_max_shift_pips: 60` refuses `case_b_shift_too_far` when the recalculated first leg lies more than 60 pips from Go's zone shallow edge; `max_entry_distance_atr: 1.5` refuses `entry_too_far_from_price` when it rests more than 1.5 ATR behind the executable quote at publish; `forming_card_max_distance_atr: 1.0` sends no SETUP FORMING card for a plan whose first leg is more than 1 ATR behind the quote (the fill creates the card, an unfilled plan expires silently). Why: on 22-23 Dec four XAU Demand plans rested 216-220 pips from price, waited 60 minutes and expired with a card each. Replay 1 Sep - 18 Dec (569 case b plans): shift 0-30 / 30-60 / 60+ pips = fills 176 / 131 / 65, mean R -0.01 / +0.17 / -0.03; the pre-registered rule gives 60 rather than 30 (evidence weak: the 30-60 edge is in 1 Sep - 24 Oct). Both refusals release the thesis claim and the entry corridor before the group slot is taken; a resting plan holds them only for its entry window (13 unfilled plans of 17-23 Dec: 593 minutes, 328 of them with a shift over 60 pips). `forming_card_distance_atr` and `forming_card_deferred` are in the plan snapshot admission. Rollback: delete the three keys. FX, scalps, HTF swing and manual `/algo` do not read them.
- **PR-FXT1: how each FX pair moves and whether its entry / stop / targets / break-even should be re-tuned per pair (research; no config change, nothing to deploy).** Part A is two read-only scripts, `algo-bot/scripts/fxt1_fx_retune.py` (movement, noise, costs) and `algo-bot/scripts/fxt1_grid.py` (105-configuration exit grid, entry depth, sessions, the pre-registered rule), run on broker bars from 1 Jan to 18 Dec 2026 (D = 1 Jan-31 Aug picks, A = 1 Sep-18 Dec confirms, B = live trades). Verdict: no pair passes the rule, so EURUSD, GBPUSD, USDJPY and GBPJPY keep today's stop band, 1R+2R targets and break-even at 1R. No configuration of the grid has a positive mean net R in D on any pair; the stop band is not the lever (Go's own technical stop is under the band minimum on 91-97% of M5/M15 setups, so today's stop is the band minimum), and `entry_clips` does not split an FX entry. The full report is in the PR description.
- **PR-SEL2: three setup-selection rules on the zone strategies, with a live guard (owner decision 22 Dec 2026; Analysis Engine + config + Algo Bot guard; deploy the Analysis Engine and the Algo Bot).** Shipped on technique grounds from the SEL1 study (PR #962); none passed SEL1's statistical rule, each pointed the same way in the discovery replay, the confirmation replay and the live trades. **R1** `require_location: true` on supply (v17), demand (v15), order_block (v15) and fvg (v15): a BUY in premium or a SELL in discount of the H1 dealing range (the closed H1 bars of the last 24 h, the middle of the entry band in it) is refused, `location_against`. **R2** `refuse_against_h1_trend: true` on fvg: a BUY in an H1 downtrend or a SELL in an H1 uptrend (the engine's own H1 bias; neutral passes) is refused, `against_h1_trend`. **R3** `minimum_departure_atr: 5.92` on order_block (the top-tercile cut of its own discovery setups in the SEL1 run): a block whose departure from its band is below it, in ATR of its frame, is refused, `departure_weak`. Each rule lives in its strategy's own package, applied last so that it refuses only what would otherwise publish, counted `strategy_refused{reason}`; a factor that cannot be computed on closed bars never refuses. The setup evidence carries `pd_position_h1`, `h1_trend` and `departure_atr`. Every other strategy, and these four with the keys deleted, are unchanged; the version bump starts each strategy's GATE1 tier again. New `execution.selection_rules` and `app/autotrade/selection_guard.py`: `/recon` prints per rule the live mean R of the rule's strategies since their version went live beside the SEL1 rows and the replay of what the rule refuses, and after 30 live trades flags a mean that is not better than the pre-deploy mean (one owner message per rule and version; a report only). Rollback: delete the one-line key(s) in `config/analysis.yml` (and, for the guard, `execution.selection_rules`). docs/strategies/selection-rules.md.

- **PR-SEL1: which setups win? Setup-selection factors per strategy group, found on one period and confirmed on another (read-only study tooling; no change to strategies, config, execution or schemas).** New `algo-bot/scripts/sel1_setup_selection.py` labels every plan the planner would publish on master geometry over the Analysis Engine replay (1 Sep to 18 Dec 2026, PAR1 execution model: differences only) and every broker-settled live trade (`par1_broker.py` + the `fxr1_loss_attribution.py` join, R = money over money at risk), computes 17 causal factors per setup (freshness, H1/H4 trend, premium/discount location, structure frame, departure, zone width and age, entry depth, room, level confluence, liquidity sweep, session, news, confirmation pattern, H1 volatility regime, SL60 case) and runs the pre-registered hypotheses H1-H8 per strategy group (zone, level, other, each strategy) through a fixed rule: Discovery (replay before 16 Nov), Confirmation A (replay from 16 Nov, 90% day-bootstrap interval excludes 0), Confirmation B (live), removing the worse side raises the mean R, and the sign holds once per thesis. Everything else is exploration and labelled CANDIDATE. `--selftest` checks causality (bars that had not closed at the setup's as-of time are poisoned), non-overlapping splits, the verdicts on fixtures and the read-only source guard. **Deploy**: nothing.
- **PR-Q2: confirmed entry per strategy and symbol (Algo Bot + config; deploy the Algo Bot).** New `execution.confirmed_entry` (per strategy and symbol; everything not listed trades as before): a listed strategy waits for a tap of the published band within 60 minutes, then a lower-timeframe (M1; M5 for an H1 setup) change of character within 60 minutes of the tap, and places one market order or none. A replay of 1 Sep to 18 Dec 2026 tested 13 standard strategies on five symbols: none qualified once per thesis (Break & Retest EURUSD passed on entries, +0.54R, but not once per thesis, +0.29R [-0.16, +0.69]; on XAU the CHoCH entry was -0.27R against the touch), so the table is empty and nothing changes at runtime. docs/strategies/confirmed-entry.md. PR-Q2b (below) is on the same branch.
- **PR-Q2b: XAU refuses SL60 case a (Algo Bot + config; deploy the Algo Bot).** New `execution.entry_risk.case_a: refuse` in the XAU pack: when Go's zone shallow edge is within 60 pips of the structural stop (the stop would be pushed out to 60 pips from the entry), the plan is refused as `case_a_refused` instead of traded. Case b (entry recalculated at S+60/50/40 with the S+15 risk leg), case c, a live quote inside or through the ladder, FX, the scalp lane, the HTF swing lane and manual `/algo` are unchanged. The `confirmed_entry` table is empty (the EURUSD row of #961 is removed: it did not pass once per thesis). Evidence: a replay of 1 Sep to 18 Dec 2026 over 13 standard XAU strategies, four geometries against today's (G1 case a keeps its structural stop, G2 case a refused, G3 one entry at E1, G4 one entry at E2); only G2 met the pre-registered rule (pooled difference +0.03R, 90% CI [-0.00, +0.07], both halves positive, counted once per thesis +0.03R). In-sample, small, and the model is only valid for differences: see the PR. Observability: the plan snapshot admission carries `sl60_case` and `geometry_variant`, counter `xau_geometry{case,variant}`, and `/recon` prints live mean R by case against the replay row (`execution.geometry_baseline`) after 30 settled entries and 21 days. Rollback: delete `case_a: refuse` from `config/instruments.yml`. docs/strategies/sl60-fixed-stop.md.

- **LOT1: the risk-tier and day-brake multipliers no longer take an XAU Auto ladder below 0.04 lot (Algo Bot + config; deploy the Algo Bot).** New `execution.auto_sizing.min_lots_after_multipliers` (XAU 0.04; FX and manual `/algo` unchanged). The ladder is `min(max(base lots x tier x brake, 0.04), base lots)`, never above the full 4% size; stop, entry, targets and risk-leg scaling are unchanged. This raises the risk of probation and braked XAU plans (at $1,100 and a 60-pip stop, about 2.3% of equity instead of under 1%). The number of targets still follows the room to the opposing barrier, not the lot (docs/risk-tiers.md).

- Supply and Demand form zones on M15 and H1 and confirm reactions on M5. Their strategy configuration rejects lower-timeframe origins.

- **Cleanup: dead one-off study tests and study write-ups removed (owner, 17 Dec 2026).** Deleted `s1`..`s6_replay_study_test.go` and `s7_depth_study_test.go` (each skipped unless a `S*_STUDY_OUT` variable was set, so CI never ran them; they were one-off replay studies of releases long shipped), `docs/research/fxr1.md` and `docs/research/par1.md` (how-to for two read-only studies; each script's docstring already says how to run it) and `docs/strategies/key_level-kl14-attribution.md` (a 125 KB measurement write-up; `docs/` describes the system as it is, a measurement belongs in its PR and CHANGELOG, as CONTRIBUTING says). Kept: `docs/research/math1/` (production config comments cite it). The conclusion of KL14 stays in `key_level.md`. No runtime change. **Deploy**: none.
- **Removed the Go test that compared the HTF swing payload with the shared example (owner, 17 Dec 2026).** `TestSwingKafkaPayloadMatchesTheSharedExample` read the production `config/apexvoid.yml`, so any config edit could break it (it failed CI once for that reason, for no change to the swing strategy). The Python adapter test still reads `contracts/analysis/examples/opportunity-htf-swing-payload.json`; nothing else changes. **Deploy**: none.
- **CI is four jobs, nothing else (owner, 17 Dec 2026).** Python (compile + unit tests), Go (build, vet, unit tests), C# (build + unit tests), `docker compose config`. The eleven read-only research-script self-test steps (KL12, X0, KL14, GATE1 table, FXR1, strategy statistics, PAR1 x3, MATH1, SL60) are no longer run by CI; the scripts are still compiled by the Python job and each keeps its `--selftest` to run by hand. No runtime change. **Deploy**: none.
- **XAU auto plans risk up to 4% of equity per trade; manual plans up to 5% (owner, 17 Dec 2026; was 2% for both).** `config/instruments.yml` XAU `sizing.auto_risk_percent: 4.0` beside `risk_percent: 5.0` (manual); only `build_trade_plan_from_strategy_match` (the Algo Bot) reads it (`pack_risk_sizing(auto=True)`), manual plans, FX and the swing lane do not (total loss at the stop including the risk leg, floored to the 0.01 step, minimum lot 0.01; the group ceiling follows). Lots at the usual equities and stops are in `docs/risk-tiers.md`; at $700 a 60-pip stop is 0.04 lot ($24), at $1,000 0.06 lot ($36). The day brake (-2R) is now about -8% of equity. GATE1 probation (x0.25) and the day brake (x0.5) scale this, never raise it. Tests moved from 2% to 4% on purpose (`test_fx1_sizing`, `test_sl60_fixed_stop`, `test_x3_auto_ladder_ratios` smallest two-leg equity $750 -> $400, `test_gate1_probation_risk`). **Deploy**: Algo Bot (config). **Rollback**: `risk_percent: 2.0`.
- **PR-SL60: every standard XAU Auto Algo trade has a 60-pip stop and the entry moves to fit it (owner rule 17 Dec 2026; Analysis Engine + Algo Bot + config + executor test; deploy the Algo Bot and the Analysis Engine together).** The stop of a standard (non-scalp) XAU plan is exactly 60 pips from its first entry. Structure sets the stop level; when it needs a wider stop the bot no longer refuses (`risk_exceeds_execution_envelope`, the PR-E1 band cut, `risk_capped_entry_zone_unavailable`) and never compresses it: the entry is recalculated. Analysis Engine: `stop_envelope.refuse_wide: false` for XAU (the detectors get no `execution_stop_max_pips` / `deep_entry_minimum_width_pips`; FX, the scalp lane and the HTF swing keep every reason code, FX envelopes are byte-identical on the replay captures); the 50-70 envelope stays on the opportunity as a hint. Algo Bot, `execution.entry_risk` (XAU `enforce`, `fixed_stop_pips: 60`, `leg_offsets_pips: [60, 50, 40]`, `risk_leg_offset_pips: 15`, `allow_entry_beyond_zone: true`; `maximum_stop_pips` is refused at load, no alias): case a, Go's zone within 60 pips of the structural stop S: zone kept, stop moved out to 60 pips (never in); case b, farther: ladder at S+60/50/40, risk leg S+15, published even though it is deeper than Go's zone; case c, the entry would sit beyond the structural level L: refused `noise_exceeds_fixed_stop`, counted, S/L/buffer logged; case d, quote already inside or through the ladder: unchanged. Targets stay dynamic at `E1 +/- k x 60` pips (count rule and close ratios unchanged), size 2% at the 60-pip stop. Every standard XAU leg is cancelled at `entry.expires_at` (confirmation-bar close + 60 min; verified in the executor, `EntryExpiryRuntimeTests.cs`). New measures: `sl60_geometry{strategy,case}`, `noise_exceeds_fixed_stop`, `entry_wait_seconds`, `entry_expired_unfilled{strategy,case}`, `late_fill` (must be 0), plan-snapshot fields `sl60_case`, `structural_stop_price`, `level_price`, `noise_buffer_pips`, `entry_shift_beyond_zone_pips`, `fixed_stop_pips`. Replay of the five captures, master against the branch: `algo-bot/scripts/sl60_replay.py` (numbers in the PR). Rollback: `entry_risk.mode: "off"`, `stop_envelope.refuse_wide: true` and `deep_entry_minimum_width_pips: 30.0`. `docs/strategies/sl60-fixed-stop.md`; RC-1 (`rc1-risk-capped-entry.md`) is superseded. Not changed: scalp lane, HTF swing, Manual /algo, FX, exposure rules; no ansible-library change (it carries no `entry_risk`).
- **PR-MATH1: every strategy threshold is a formula on measured noise, not a fixed pip number (owner rule 17 Dec 2026; Analysis Engine + config + read-only research tooling; live on demo).** New `algo-bot/scripts/noise_calibration.py` measures, on 15 symbol x timeframe series (XAU, EURUSD, GBPUSD, GBPJPY, USDJPY on M5, M15, H1; 1 Sep to 15 Dec 2026, H1 from 2 Aug): the spread, the penetration that held (q50/75/90), the break that was real (Youden J, AUC), the sweep that reversed, the retest touch, the level cluster and the FVG gap and width, each with a 90% bootstrap interval (`docs/research/math1/report.md`). Fourteen strategies now read `threshold = max(<name>_atr x ATR of the structure frame, <name>_spread_multiple x spread)` through one pure helper (`strategyutil.NoiseThreshold`): confluence_zone v6, supply v16, demand v14, order_block v14, fvg v14, ifvg v5, crt v5, break_retest v6, round_number v2, asia_range v4, shock_retest v4, range_scalp v3, impulse_retrace v3, htf_swing v2 (each bump resets GATE1 to `new`). Every removed number and its replacement is in `docs/research/math1/thresholds.md`; every setup publishes its resolved thresholds in pips and in ATR (`threshold_*_pips`, `threshold_*_atr`). The instrument stop envelope (XAU 50-70 pips) is untouched and still refuses, never compresses. **The engine has no live quote**, so the spread term is the median spread of the plan-admission sample, `price_scale.calibrated_spread_pips` in `config/instruments.yml` (EURUSD, GBPUSD, USDJPY 0.0, GBPJPY 1.0, XAU 1.0; demo-account spreads, not market spreads: re-measure on the live feed). **Effect on XAU (replay on the same captures, `docs/research/math1/replay.md`):** round_number 117 -> 1, shock_retest 26 -> 2, impulse_retrace 5 -> 0, range_scalp 223 -> 93, crt 70 -> 24, break_retest XAU 27 -> 60; the cause is the size of three thresholds (stop buffer q90 = 1.05 ATR = 45 pips at the median M5 ATR, was 5; scalp entry band 0.85 ATR = 37 pips, was 3; CRT structure-shift buffer 0.56 ATR, was 0), with q75/q50 alternatives measured in the same document. No outcome difference is separable from noise. Section 3 (`docs/research/math1/ratios.md`, report only, no value changed): no close-strength minimum, confluence floor or `minimum_facts` is separated by outcomes except that order_block's floor 2 beats its one-star candidates (n=15). `cmd/replay` gains `-set strategy.key=number` (study only). The real-bar replay fixtures that test a mechanism now replay with the pre-MATH1 thresholds written as spread terms (`replaycapture/legacy_thresholds_test.go`); `htf_swing`'s quality overall is summed in name order so its published payload is byte-stable (the shared example's id changed with the version). **Deploy**: Analysis Engine only. Ansible: none; the repo's `config/` is the production configuration (see the FX3 correction below), so no `group_vars` mirror is needed. Rollback: revert the PR.
- **One statistical yardstick for every strategy (`algo-bot/scripts/strategy_math.py`, read-only research tooling, no runtime change).** One trade per thesis (a zone re-signalled eight times is one trade, not eight), then per strategy: win rate with the Wilson 95% interval, mean R, sd, t statistic and 95% interval, the posterior probability that the true mean is below zero (normal prior, tau 0.5R), the number of trades needed to see a 0.25R edge at 5% error and 80% power, and the Kelly fraction; below 8 independent fills it computes nothing. First run, XAU replay captures, all 13 strategies: 158 independent fills, +0.11R per trade (95% -0.08 to +0.31), so the whole book is not yet distinguishable from zero; only Order Block is called negative (8 fills, -0.52R, P(mean<0) 0.96); every other strategy is `unknown` and needs 66 to 273 trades to be judged. Run: `python algo-bot/scripts/strategy_math.py --replay <cmd/replay binary> --out <dir>` or `--rows <settled trades json>`. **Deploy**: none.
- **Flip Zone v7 (FZ-1): the deep-entry fit every other zone strategy has (owner, 17 Dec 2026; Analysis Engine).** Root cause found while sweeping the zone strategies' parameters on the replay captures: Flip Zone was the only zone strategy that went through `StopBudget.Apply` (refuse a stop wider than the cap, never move the entry) instead of `StopBudget.Fit` (cut the entry band to the part from which the stop is within the cap, the invalidation never moving; PR-E1). With the shipped invalidation buffer most flip zones are wider than the XAU 70 pip cap from their proximal edge, so almost every one was refused: on the nine XAU captures of 13 Nov - 3 Dec v6 published 2 setups (0 filled), v7 publishes 10 (6 filled). `strategyutil.TechniqueSpec.DeepEntry` (default off, so Trendline is unchanged) is set by Flip Zone; the cut band carries `stop_budget_deep_entry`; `Candidate.Structure` keeps the whole zone; setups within the cap are byte-identical. Version v7 (ids change once). Demand and Supply parameters were swept (46 variants, one leaf at a time, same value in both) and the shipped values are at or next to the best the data can distinguish (no variant improves both, every interval includes zero): no parameter change is made. `scripts/zone_sweep.py` is the tool. **Deploy**: Analysis Engine (`analysis.strategies.flip_zone.version: v7`). **Rollback**: revert and `version: v6`.
- **The trade card no longer shows the `Risk: probation x0.25` line (owner, 17 Dec 2026).** Removed from `setup_card.format_plan_published_root_card` (and its lookup); the plan still carries `risk_tier:` / `risk_multiplier:` tags, the snapshot's admission still records them, and `/recon` still shows the tier table. Sizing is unchanged. **Deploy**: Algo Bot.
- **GATE1 judges with statistics, not a bare mean (owner, 17 Dec 2026).** A strategy now also goes on probation when the probability that its TRUE mean net_r is below `min_expectancy_r` reaches 0.90 (normal posterior with prior N(0, 0.5R^2), sample sd floored at 0.1R), judged from 8 settled trades instead of waiting for 15: eight stops in a row is probation, a noisy record with a slightly negative mean is not. The 15-trade mean rule, the recovery rule (10 trades with a non-negative mean), the x0.25 size and everything else are unchanged; the probability is stored as `p_below` in each tier state. New `live_risk_tiers.confidence` (0.90; 1.0 switches it off), `confidence_min_trades` (8), `prior_sd_r` (0.5), validated at load. Only size moves. **Deploy**: Algo Bot (config + code). **Rollback**: `confidence: 1.0`.
- **Demand, Flip Zone and Order Block trade on probation until they prove themselves (owner, 16-17 Dec 2026; nothing is switched off).** December XAU: Demand 12 trades, 33% wins, -2.34R (the only strategy with a sample that is clearly negative; its own replay in `docs/strategies/demand.md` was negative in every slice and Supply flat), Flip Zone -1.99R on 2 trades (too rare to judge). GATE1 could not act on them: it needs 15 settled broker-deal trades and settlement started mid December, so every strategy still showed `new` at full size. New `execution.live_risk_tiers.probation_strategies: [demand, flip_zone]` (catalog ids, validated at load): such a strategy is on probation (x0.25 of its risk, the same size path as GATE1, never below the minimum lot) from its first plan, on every symbol, and leaves it after 10 settled trades with a non-negative mean, or when the owner removes it from the list. The `/recon` card names the list. Order Block (17 Dec): its replay holds about 9 independent fills, none reached 2R, and every BUY against H1 and M15 stopped; the code matches its doc, so it is sized down, not changed. Strategy logic, stops, entries and targets are untouched: I did not tune Demand or Flip Zone without data, the existing replays do not support a change (see `docs/strategies/demand.md`). **Deploy**: Algo Bot (config + code). **Rollback**: empty the list.
- **XAU risks 2% of equity per trade (owner, 16 Dec 2026).** XAU kept the owner equity table (`sizing.apply: false`): about 0.12 lots plus a 0.05 lot risk leg at $1,000, roughly 7-9% of equity at the stop on a small account, so a run of stop-outs cost 25-30% of it (8 and 10 Dec: -$345 and -$505). `config/instruments.yml` XAU `sizing` is now `mode: risk`, `risk_percent: 2.0` (the unapplied 6 Nov 5%-tapering table is removed): the TOTAL loss at the stop, the separately-sized risk leg taken out of the budget, is at most 2% (pinned by a test over the ladder and the risk leg). `trade_plan_builder` now raises any risk-sized volume below the broker minimum lot to exactly 0.01 (the executor refuses it), scaled by GATE1 or not: at equity below about $250 the minimum lot exceeds 2%. Scalps keep their own 0.5%, the swing lane its own 2%; GATE1 tiers and the day brake scale this size, never raise it. Tests updated on purpose: `test_fx1_sizing` (XAU was pinned to the equity table), `test_x3_auto_ladder_ratios` (the two-leg volume is at $708, not $200) and the XAU cases of `test_gate1_probation_risk`. **Deploy**: Algo Bot only (config). **Rollback**: restore the previous XAU `sizing` block (`apply: false`).
- **XAU exits are dynamic: four levels only where the technical structure can hold them, otherwise two (owner, 16 Dec 2026).** Every XAU plan carried the fixed 1R/2R/3R/4R ladder (40/20/20/20), whatever stood in front of it: for a Go plan the worker passed no room cap to the policy (`available_target_room_pips = None`). Now, for a non-scalp plan on an instrument that declares `targeting.room_reduced_target_r_multiples` / `room_reduced_close_ratios` (XAU: 1R and 2R, 50/50, break-even after 1R), the room to the nearest opposing barrier of Go's zone book (`target_room.measured['room_pips']`, `execution_policy.room_cap_pips`) decides: room for 4R keeps the 1R-4R ladder; room for 2R but not 4R takes two targets; room for 1R only keeps the existing single 1R target; below 1R the plan is refused as before (`fixed_rr_room_insufficient`). No opposing barrier: the full ladder. Scalps keep their own 1R/2R. Stop, entry ladder and size are unchanged (pinned by test). The new keys are validated at configuration load (`instruments._validate_room_reduced_ladder`); `target_room_reduced_ladder` is recorded in the plan snapshot's measurement. Remove the two keys to restore the fixed ladder. **Deploy**: Algo Bot (config + code). **Rollback**: remove `room_reduced_*` from the XAU `targeting` block.
- **PR-GATE1: Auto Algo risk follows each strategy's settled expectancy; after -2R in a day the rest of the day trades at half risk. Nothing is switched off (owner rule 16 Dec 2026).** New `algo-bot/app/autotrade/live_gate.py`. Per strategy x symbol, from `algo_auto` rows booked from the broker's deal (`exit_source = 'broker_deal'`; estimated and `unattributed:*` rows never count), current strategy version only: fewer than 15 settled trades is `new` (full risk), a mean `net_r` over the last 30 at or above 0 is `full`, below 0 is `probation` at x0.25 of the risk; recovery after 10 settled trades with a non-negative mean, or a new version. The day brake latches when the day's realized `net_r` since the 21:00 UTC roll reaches -2.0 and sizes every later Auto plan of that day x0.5 on top of its tier. Only size moves: `risk_percent` (risk-sized plans, scalps in risk mode, the swing lane) or `risk_multiplier` (owner-equity-table plans, XAU) and the XAU risk leg's lots are scaled in `trade_plan_builder` / `swing_lane`; stop, entry, targets and ladder are unchanged (pinned by test); a size below the broker minimum lot is published at exactly 0.01 lot (the executor would refuse it) with the effective risk on the plan. Manual `/algo` and manual trades are untouched. Plans carry `risk_tier:` / `risk_multiplier:` tags, the card shows `Risk: probation x0.25`, `/recon` shows the tier table, the day's R and the brake, Telegram cards on every tier change and when the brake engages, counters `plan_risk_tier`, `day_brake_engaged`, gauge `strategy_tier`. Config: `live_risk_tiers` and `day_brake` in `config/execution.yml` (fail-closed validation; `mode: off` restores the old behaviour). `scripts/gate_tiers.py` prints the table from a read-only session. Docs: `docs/risk-tiers.md`. **Deploy**: Algo Bot only; merge after `/recon` has shown a gap under $20 for 2 trading days. **Rollback**: `mode: off` in both sections.
- **PR-FXR1: where do the FX and XAU strategies lose? (read-only study tooling; no change to strategies, config, execution or schemas.)** New `algo-bot/scripts/fxr1_loss_attribution.py`: joins the broker's own deals (`ctrader-feed --export-deals`, `par1_broker.py`) to `auto_trade_results` / `auto_trade_plan_snapshots` / `analysis_opportunities` (read-only `SELECT`s in a read-only transaction) and bid bars, and reports per strategy x symbol (FX first, then XAU) n, win rate, expectancy, net R and $, the exit path and its share of the R lost, stop placement (pips, M5 and M15 ATR, winners' MAE, losers stopped inside the M15 noise band that reached TP1 within 4 h), entry location and premium/discount, with or against the H1/H4 trend, session, news, day, confirmation pattern, cost (commission + spread + slippage) against the gross edge with a flag where the cost exceeds 30% of the average win, the splits that separate losers from winners (10+ trades a side) and one verdict line per losing strategy naming the change and the file and function that own it. R is broker money over money at risk (`par1_model.py`). `par1_broker.py` plan rows gain `gross`, `commission`, `risked_units`, `money_per_unit` and `targets_booked` (additions only). `--selftest` (with the read-only source guard) runs in CI. Docs: `docs/research/fxr1.md`. **Deploy**: nothing.
- **PR-PAR1b: the Python-against-Go study compares plans with plans, adds the live column and fixes its inputs (research tooling; no change to strategies, configuration, execution or schemas).** Review of PAR1 at `50a85e3` found the two sides at different stages: Python was published TradePlans (execution stop), Go was the raw `cmd/replay` envelope (structural invalidation, before F1 freshness, the XAU zone ladder, the stop envelope and RC-1). New `algo-bot/scripts/par1_go_plans.py` feeds the envelopes, offline and in time order, through the production `GoOpportunityPolicy.on_creation`, `dispatch_closed_bar` -> `worker._handle_event` (admission, activation, arbitration, `_publish_trade_plan_v8`, the plan builder) on fakeredis with a simulated clock, quote from the capture's M1 bars (bid = bar, ask = bid + 0.30), and writes one JSONL row per Go TradePlan and one per refusal with its reason code (stubs named in the header: Redis, Postgres, an empty fresh zone book, no news, no exposure state, as on the Python side). `par1_study.py`: `--go-plans` is the main Go input, `--go` only feeds the detection-level table and the faithfulness check; optional `--db-url` adds the live column (`auto_trade_results` `algo_auto` joined to `auto_trade_plan_snapshots`, only `exit_source = 'broker_deal'` counts, estimates and `unattributed:*` listed apart, read-only transaction) and the checks "replay vs September shadow opportunities" (warning at the top below 70%) and "live vs simulated Python"; scalps on the Go side come from `strategy_catalog.py` (`impulse_retrace` was missing); every Python strategy name must be in `NAMES` or `NO_GO_EQUIVALENT` or the run fails; config sha256 in the header; report sections in the requested order. `par1_python_replay.py`: bars are bid bars (`bid = price`, `ask = price + 0.30`; it was `price - 0.15`, a 1.5 pip error). `cmd/replay -capture` now honours `-setup-png-dir` / `-opportunity-id` (comma-separated prefixes) for the setup PNGs of the ten largest differences. `ctrader-feed --export-bars`: 30 s per request, 10 minutes per timeframe (it was one 5-minute budget for all; run it on a weekend, it signs a second session into the live account). CI runs both `--selftest`s; `docs/research/par1.md` has the exact command sequence. **Deploy**: nothing (no service changes).
- **ACC1: every closed position is booked from the broker's deal (exit, commission, swap) and the books reconcile to the balance each day.** Root cause of the estimated exits: `cTrader.OpenAPI.Net` 1.4.4 cannot decode `ProtoOADealListByPositionIdRes` / `ProtoOAOrderListRes`, so every deal and order-history lookup timed out (164/164 and 17,365 over 7-11 Dec), and resting orders that filled and closed inside one poll were never found. The executor decodes both, never books the stop price for a slipped exit (`estimated_quote`), settles every closed or vanished-resting position from its deals (queue with backoff, one lookup per loop, 2 s timeout), handles `POSITION_NOT_FOUND` on a stop amend without restarting the session (the 10 Dec 13:30 crash), and refreshes the account balance every 60 s (it was read once per session). Algo Bot: money columns on `auto_trade_results`, `auto_trade_position_settlements`, `daily_balance_recon`, `scripts/settle_history.py`, `/recon` and a 21:00 UTC reconciliation (`recon.alert_usd: 20`). Trading logic (strategies, gates, ladder, sizing, stops) is unchanged; close classification and history reconciliation that always failed now receive data. Docs: `docs/settlement.md`. No ansible change: the repo `config/` is production. Deploy: executor and Algo Bot together, then run `settle_history.py`. Rollback: redeploy the previous images (the new columns and tables are additive).
- **PR-SW1: XAU HTF swing plan, `htf_swing` v1 (owner 9 Dec 2026; Analysis Engine + Algo Bot + cTrader executor + config; live on demo, no shadow mode).** A second kind of trade beside the intraday book: D1 bias, H4 point of interest, M30 setup, M5 execution, traded on its technical stop and targets (no pip cap, no fixed R ladder), risking exactly 2% of equity at the stop, two 50/50 limit legs, TP closes 50/30/20 or 60/40, stop to break-even after TP1, each stage posted to Telegram with a written analysis. It runs in its own `swing` exposure lane: it never blocks an intraday trade, and one swing group per symbol is allowed. M30, H4 and D1 are newly fed for XAU; the intraday higher-timeframe bias and higher-frame zone agreement skip them, so intraday opportunities are unchanged. The shared higher-timeframe bias no longer lists H4 (production never fed it). **Measured on the local history: no plan published, so no edge is known** and publications should be expected to be rare. Spec: `docs/strategies/htf-swing.md`. **Deploy**: config, then Analysis Engine, Algo Bot, executor; the account must be Hedged; no ansible change. **Rollback**: `htf_swing.enabled: false` in both `analysis.yml` and `auto-algo.yml`.
- **F1: a confirmed XAU reaction may be entered for 60 minutes (9 Dec 2026 review; Algo Bot + config, live on demo).** Standard XAU setups still waiting 60 minutes after the close of their confirmation bar expire `reaction_stale`, and a published plan's entry window ends there (unfilled legs withdrawn, filled legs managed as before). A capped plan that lapses unfilled releases its thesis. Scalps, one-price Trendline, FX and Manual `/algo` are unchanged. New evidence columns `confirmation_age_seconds_at_fill` and `approach_body_atr` on `auto_trade_fills` (added automatically at start). The boundary was chosen after looking at the history; the 17 trades it would have prevented netted +0.58R (-6.67R without one 4 Dec winner). **Re-check at about 60 post-deploy standard XAU trades** against +0.38R per trade (the up-to-60-minute bucket) and roll back if worse in both halves. Rollback: XAU `execution.reaction_freshness.mode: "off"`. [f1-reaction-freshness](docs/strategies/f1-reaction-freshness.md).

- **Fast Go CI: the replay tests share identical replays, run in parallel and read trimmed fixtures (test-only; no Analysis Engine behaviour change).** The `replaycapture` package took about 11 minutes unloaded and failed the 10-minute Go default in CI. Every replay test now goes through `memoReplay` (`replay_memo_test.go`): one real replay per distinct configuration, capture bars and options in the test binary, with the replay's telemetry merged into each caller's recorder (`telemetry.Recorder.Merge`); replay tests call `t.Parallel()`; the three heaviest fixtures (`break_retest_eurusd_2026-11-19`, `flip_zone_xau_2026-11-18`, `impulse_pullback_xau_2026-12-02`) and the S1 fixture are cut to the M5 warm-up their setups need (no bar edited; `provenance.trimmed` says how) with every assertion unchanged. The package now runs in about 3 minutes on 4 cores; the CI Go step timeout is 15 minutes (was 40).

- **S7: Key Level major book vs `analysis.history.depth` (read-only study; no configuration or strategy change).** Raising `history.depth` M15 and H1 to 2000 was proposed so the XAU major book sees more history. It does not: the book reads the legacy frames capped by `legacy_read.window_bars` (H1 400, M15 250), so with the depth at 2000/2000 every Key Level candidate and counter is identical on all five production bar sets (M5 24 Nov - 3 Dec 2026; XAU major levels by source round 501, session 3959, swing H1 845, swing M15 492, both ways) while the analysis time per M5 event rises about 20% (18 -> 22 ms on XAU). Depth is therefore left at 1000/500. Raising the windows changes the result (XAU 35 -> 22 setups) and takes about 4x the time; that is a separate owner decision (it affects every strategy). New `TestS7DepthStudy` (skipped unless `S7_STUDY_OUT` is set) and a section in `docs/analysis-engine-windows.md`. No deploy.
- **S2: Confluence Zone v5 reads independent structures on M5, M15 and H1 and publishes a confirmed reaction only (owner 23 Nov and 2 Dec 2026; Analysis Engine, live on demo, no shadow mode).** (1) `structure_timeframes: [M5, M15, H1]`: the structures of every frame (each on its own bars) are pooled, a longer-frame structure supports a region of a shorter frame; the touch and confirming candle stay on M5; the same kind and side overlapping across frames is one source; a longer-frame structure is support (and sets the stop) only if it covers the entry band's proximal edge; the zone's frame is the lowest among its members, an M15/H1 zone is withdrawn by a close of that frame beyond the overlap's far edge (`structure_close_buffer_atr: 0.1`) and carries `structure_tf_*` evidence. (2) `require_confirmation: true`, decided from production: bare-touch Confluence Zone trades are **-1.69 R on 22 trades** (XAU +1.05 R on 4, FX -2.74 R on 18) against confirmed **+13.59 R on 77** (XAU +13.97 R on 27), so the touch-only branch never publishes. Geometry, targets, `expiry_hours` unchanged. Refusals now on `strategy_refused{strategy="confluence_zone",reason,timeframe}`. Version v5 (ids change once). **Replay** (production bars, M5 24 Nov - 3 Dec): FX 105 confirmed + 224 bare -> 163 confirmed + 0 bare; **XAU 4 confirmed + 12 bare -> 0** (the one XAU thesis is blocked by an opposing M15/H1 structure; see the doc); the rollback replays identical to master on all five symbols. **Finding for the owner**: of 9 closed production trades in the window v5 republishes 3 (+0.02 R) and drops 6 (-1.36 R, both XAU trades); XAU, the best Confluence Zone symbol (+16.0 R from 16 trades 22 Oct - 25 Nov), has no setup under v5 in the replayable window, so judge it on its live trades. Tests: `internal/replaycapture/s2_confluence_zone_test.go` (real XAU bars of 25 Nov and GBPUSD bars of 26 Nov: H1 zone, mirrored market, rollback, truncated history, refusal counters), `confluencezone/s2_frames_test.go` and `s2_config_test.go`. **Deploy**: Analysis Engine only. **Rollback**: `require_confirmation: false` and `structure_timeframes: [M5]`.
- **S6: Impulse Pullback v6 is evaluated on closed M5 bars with an M5 confirmation; M1 only executes (owner 23 Nov and 2 Dec 2026; Analysis Engine + Algo Bot scope; live on demo, no shadow mode).** v5 was evaluated on every closed M1 bar and confirmed the reaction with an M1 candle (the last named exception of the Q0 architecture test). v6: `evaluation_timeframe: M5`, the context snapshot is the last closed M5 bar, the reaction at the reference is an M5 candle (`strategyutil.ConfirmReaction`, a bare touch never publishes), the quantities v5 sized in M1 ATR are read in M5 ATR x `reference_atr_scale: 0.4` (the measured median M1-ATR / M5-ATR ratio on the production XAU bars), the stop is v4's unchanged (30-40 pips). Evidence `m5_bounded_pullback` and `m5_continuation_trigger`. The Algo Bot's scope for the strategy now accepts M5 (and still M1 for the rollback): **deploy the Algo Bot before the Analysis Engine**. The architecture test has no exception left; the v5 reading survives only as the config-gated `execution_rollback.go`. Version v6 (ids change once). **Replay** (production XAU bars, M5 24 Nov - 3 Dec; M1 is only ~33 h in Redis): v5 1 setup (a bare M1 touch) -> v6 5 setups, all M5-confirmed (bands 14-19 pips, stops 30-39 pips); the rollback replays identical to master on all five symbols; the 3 closed production trades of the window predate the M1 history, so they cannot be re-checked. Tests: `internal/replaycapture/s6_impulse_pullback_test.go` (real XAU bars of 1-2 Dec: confirmed BUY, mirrored SELL, rollback publishes the v5 touch, refusal counters, truncated history), `internal/strategy/impulsepullback/refusals_test.go`, `algo-bot/tests/test_s6_impulse_pullback_scope.py`, `test/architecture/m1_execution_only_test.go`. **Deploy**: Algo Bot first, then the Analysis Engine. **Rollback**: `evaluation_timeframe: M1` and `version: v5` (the Algo Bot scope may stay).
- **S3: iFVG v4 publishes a confirmed retest only, finds inverted gaps on M5, M15 and H1, and widens the retest band to the minimum entry zone (owner 23 Nov and 2 Dec 2026; Analysis Engine, live on demo, no shadow mode).** (1) `require_confirmation: true`: a bare first touch never publishes and `candle_confirmation_optional` is never emitted by iFVG (the global `analysis.require_candle_confirmation` stays `false`). (2) `structure_timeframes: [M5, M15, H1]`: the gap and its inversion are judged on the structure frame's own bars and ATR, the retest, its rejection, stop and entry on M5; the same inverted gap on two frames is one thesis (`duplicate_thesis`); an M15/H1 setup is withdrawn by a close of that frame beyond the gap's far edge (`structure_close_buffer_atr: 0.1`). (3) `widen_to_minimum_zone: true`: the 3-15 pip XAU band (refused by the engine as `entry_zone_below_minimum_width`) is widened on its distal edge to the 30-pip minimum (`strategyutil.WidenBandToMinimum`), the stop only outward, `StopBudget.Fit` (deeper entry or `risk_exceeds_execution_envelope`, never compressed), evidence `entry_band_widened_to_minimum`. iFVG now counts its refusals on `strategy_refused{strategy="ifvg",reason,timeframe}` (new reason `duplicate_thesis`). The engine injects iFVG's `execution_pip_size`, `deep_entry_minimum_width_pips`, `entry_zone_minimum_width_pips`. Version v4 (ids change once). **Replay** (production bars, M5 24 Nov - 3 Dec; the 22 Oct - 23 Nov window is not replayable): XAU 8 published (5 bare) -> 9 (0 bare, bands 30-55 pips, stops 40-70); FX 36 (20 bare) -> 43 (0 bare, 10 of them on M15); the rollback replays identical to master on all five symbols. **Finding for the owner**: of 6 closed production iFVG trades in the window the 2 confirmed ones (+1.18 R net) are republished unchanged, the 4 bare-touch ones (+5.75 R) are not published at their touch (2 are published later on a confirming candle). A six-trade sample, but the confirmation gate costs bare-touch winners. Tests: `internal/replaycapture/s3_ifvg_fixture_test.go` (real XAU bars of 1 Dec and real GBPJPY bars of 2 Dec: confirmed setups, widened band, M15 frame, mirrored market, rollback, truncated history, refusal counters), `internal/strategy/ifvg/s3_config_test.go`, `internal/strategyutil/zone_widen_test.go`, the structure-close adopter test. **Deploy**: Analysis Engine only. **Rollback**: `require_confirmation: false`, `widen_to_minimum_zone: false`, `structure_timeframes: [M5]`.

- **RC-1 corrected: stop exactly 50 pips from the shallow entry, always the full three-leg ladder, the risk leg always 15 pips from the stop (standard XAU, owner correction 2 Dec 2026; PR #926 was wrong on the last two).** The first RC-1 refused instead of laying the ladder (`risk_capped_entry_below_minimum_width` when the zone cut to the ceiling was under 30 pips: 410 of the 413 plans it lost, 563 to 150 plans in the replay) and stopped widening the stop to the 50-pip floor, so an invalidation 45 pips or nearer put the third leg within 10 pips of the risk leg and the planner dropped the risk leg (a 40-pip stop planned 40/30/20 and no risk leg). Now: `execution.entry_risk.minimum_entry_zone_width_pips` is 0 (off, the lever stays); the stop is exactly the ceiling from the shallow leg (the zone is cut when AE's invalidation is farther, the stop is moved out, never in, when it is nearer), so every ladder is 50/40/30 with the risk leg at 15; a one-price Trendline keeps AE's invalidation; a zone with no part within 50 pips is still refused (`risk_capped_entry_zone_unavailable`). 30-day production replay (`rc1_replay.py`, now also reports the risk leg): 577 plans admitted (baseline 580, first RC-1 150), 565 of 565 ladders have three legs 50/40/30, the risk leg exactly 15 pips from the stop and the stop exactly 50 pips from the shallow leg, 0 plans above 50 pips, 0 stops moved inward; the 12 one-price plans are Trendlines. Simulated outcome on the planner only (M15 bars, no arbitration): +8.03 R / PF 1.03 against -21.44 R / 0.93 for the baseline, paired +0.048 R [-0.008, +0.103], not significant. Tests: `test_rc1_risk_capped_entry` (BUY/SELL, AE risk 31-80 pips: always three legs, risk leg 15, never tightened; a zone wholly beyond the ceiling still refused; the thin-zone lever), three older fixtures re-based. Python suite: same 8 environment errors as master (Redis/Postgres), nothing new; the C# executor is unchanged. Rollback: `entry_risk.mode: "off"`; to restore the first merge's refusal set `minimum_entry_zone_width_pips: 30`.
- **S5: Asia Range v3 and Shock Retest v3 meet the 30-pip minimum entry zone; Shock Retest finds shocks on M5, M15 and H1 (owner 23 Nov and 2 Dec 2026; Analysis Engine, live on demo, no shadow mode).** Asia Range: the entry band is centred on the level, so `entry_band_pips` is the zone width; it was 20 and the engine refused every XAU setup as `entry_zone_below_minimum_width`. Now `entry_band_pips: 30`, and the loader fails a configured band below the injected instrument minimum (`entry_band_minimum_check`, default true). Nothing else changes. Shock Retest: (1) `structure_timeframes: [M5, M15, H1]`: a shock is found on its own frame's bars and ATR, the first pullback, rejection, stop and entry are read on M5, frame shocks older than the M5 window are skipped, the same retest on two frames is one thesis (`duplicate_thesis`), an M15/H1 setup stands on that frame's retracement band and is withdrawn by a close of that frame beyond its far edge (`structure_close_buffer_atr: 0.1`); (2) `widen_to_minimum_zone: true`: the 12-30 pip retracement band is widened on its distal edge to the 30-pip minimum (`strategyutil.WidenBandToMinimum`, shared with S4), the stop only outward beyond the widened band, `StopBudget.Fit` (deeper entry or `risk_exceeds_execution_envelope`, never a compressed stop), target judged on the final entry, evidence `entry_band_widened_to_minimum`. Shock Retest now counts every refused episode on `strategy_refused{strategy="shock_retest",reason,timeframe}` (new reasons `duplicate_thesis`, `insufficient_frame_history`; the engine's thin-zone refusal is gone). Versions: asia_range v3, shock_retest v3 (ids change once). **Replay** (production bars, XAU 20 Nov - 2 Dec; Redis holds no more M5, so 22 Oct - 1 Dec is not replayable; both strategies are XAU-only and have no production trade history, so no closed trade can be re-checked): Asia Range 0 -> 0 published (no episode in the window; refusals identical); Shock Retest 0 -> 1 (SELL 30 Nov 21:10 UTC, band 30 pips, stop 35 pips from the proximal edge marked `stop_budget_floor`); M15 and H1 shocks are mostly refused by the confluence floor (M15 11, H1 4). Forward labels: none, one setup. Rollback proof: Shock Retest `widen_to_minimum_zone: false` + `structure_timeframes: [M5]` gives 39 setups and 12 581 rejections identical to master on the production XAU capture (Detect level, apart from the new frame label); Asia Range candidates identical (0 = 0). Tests: `internal/replaycapture/s5_shock_retest_test.go` (real XAU bars: SELL, mirrored BUY, rollback, truncated history, refusal counters), `internal/strategy/shockretest/s5_test.go` (M15 BUY widened, mirror, duplicate across frames, rollback, no look-ahead, config), `internal/strategy/asiarange/s5_config_test.go`, `internal/strategyutil/zone_widen_test.go`. **Deploy**: Analysis Engine only. **Rollback**: `shock_retest.widen_to_minimum_zone: false` + `structure_timeframes: [M5]`; `asia_range.entry_band_pips: 20` + `entry_band_minimum_check: false` (candidate ids keep the code's v3).

- **S4: Break & Retest v5 widens the retest band to the minimum entry zone (owner 2 Dec 2026; Analysis Engine, live on demo, no shadow mode).** The retest band (broken reference +/- entry tolerance) is 5-12 pips on XAU, under the 30-pip minimum entry zone, so the engine refused every XAU Break & Retest (production: 5 opportunities since 22 Oct, bands 5.3-11.5 pips, none traded; replay 20 Nov - 2 Dec: 9 thin zones refused, 0 published). New `strategyutil.WidenBandToMinimum` (computes only): with `widen_to_minimum_zone: true` the DISTAL edge moves out to the instrument minimum (`entry_zone_minimum_width_pips`, injected; FX has none and is never widened), the proximal edge and the stop beyond the protected structure stay (the stop only ever moves outward, beyond the widened band), `StopBudget.Fit` cuts a stop beyond the cap with a deeper entry or refuses `risk_exceeds_execution_envelope` (never compressed, never stretched after the cut), the target room is judged on the final entry, and the candidate carries `entry_band_widened_to_minimum`; its structure stays the retest band. The engine now injects `execution_pip_size`, `deep_entry_minimum_width_pips` and `entry_zone_minimum_width_pips` into Break & Retest. Version v5 (ids change once). **Replay** (production bars, XAU 20 Nov - 2 Dec, FX about 23 Nov - 2 Dec; Redis holds no more M5): XAU 0 -> 3 published (all M5-found, 30.1-pip bands, stops 50.9-67.6 pips; forward labels 1 target, 2 stops: far too few to judge), FX 32 -> 32 identical; the stop fit is applied before the target, so some refusals move to `risk_exceeds_execution_envelope` from `no_opposing_structure` (GBPJPY 5 -> 14 and 36 -> 27; no published setup changes). Rollback proof: `widen_to_minimum_zone: false` replays identical to master v4 on all five symbols. Production FX trades (11 since 22 Oct, +3.78 R) are not touched: an instrument with no minimum zone only gains deep entries where v4 refused. Tests: `internal/replaycapture/s4_break_retest_widen_test.go` (real XAU bars of 22-23 Nov and 30 Nov-1 Dec: SELL and BUY, mirrored market, rollback, truncated history, refusal counters), `internal/strategyutil/zone_widen_test.go`, `internal/strategy/breakretest/s4_config_test.go`. **Deploy**: Analysis Engine only. **Rollback**: `analysis.strategies.break_retest.widen_to_minimum_zone: false` (version may stay).

- **S1: Supply v15, Demand v13, Order Block v13 and FVG v13 publish a confirmed reaction only, and find zones on M5, M15 and H1 (owner 2 Dec 2026; Analysis Engine, live on demo, no shadow mode).** (1) `require_confirmation: true` in each block (`strategyutil.ParseRequireConfirmation`; the global `analysis.require_candle_confirmation` stays `false`): the touch-only branch never publishes and the `candle_confirmation_optional` evidence is never emitted by these four; a zone known but not touched is observed as before and the Algo Bot keeps refusing it (`reaction_confirmation_unavailable`). (2) `structure_timeframes: [M5, M15, H1]`: an M5 zone is judged on M5's own bars and ATR (supply and demand read swings inside the 150-bar M5 window with the new `swing_relevance_bars_m5: 130`, a window fit and not a tuned value); a zone of the same strategy nested in a longer-frame zone of the same strategy is one thesis, the longer frame publishes and the M5 one is counted `strategy_refused{reason="duplicate_thesis"}` (new `strategyutil.NestedInHigherFrame`; only M5 is ever the nested one). (3) A published setup is withdrawn by a close of its own structure frame beyond the far edge by `structure_close_buffer_atr` (0.1; order block keeps `confirmed_break_buffer_atr` 0.1) x that frame's ATR. Unchanged: SD-5 `PlanEntry`, `entry_max_width_price`, `StopBudget.Fit`, targets, room, zone score, confluence floor, the 50-70 pip XAU envelope, ladders, sizing, exposure and the Algo Bot. Opportunity ids change once (the version is part of the id). **Replay** (production bars: XAU 20 Nov-2 Dec, FX 23 Nov-2 Dec; Redis holds no more M5, see the PR): XAU 49 setups, 33 of them bare touches, becomes 44 confirmed ones, 28 of them on M5 structure (supply 5, demand 9, order block 9, FVG 5); the M15 and H1 setups drop from 49 to 16 because bare touches are gone; FX 1,113 -> 322. Rollback proof: `require_confirmation: false` + `structure_timeframes: [M15, H1]` replays identical to master on all five symbols (XAU, EURUSD, GBPUSD, USDJPY, GBPJPY). **Finding for the owner**: the 28 production FVG/Order Block trades inside the replayed window, 23 of them bare touches, made +8.05 R (bare touch +5.95 R, confirmed +2.10 R, XAU alone +3.25 R); 10 of them would not be published by the new versions and made +4.60 R. A small, short sample, not a reason to change the rule, but the confirmation gate does cost trades that won here. Tests: `internal/strategy/{supply,demand,orderblock,fvg}/s1_test.go` and `s1_config_test.go` (mirrored BUY/SELL, no look-ahead, nesting, rollback), `internal/strategyutil/zone_nesting_test.go`, `internal/replaycapture/s1_zone_strategies_test.go` (real XAU bars of 24-26 Nov: `testdata/s1_zone_strategies_xau_2026-11-26.json`). **Deploy**: Analysis Engine only. **Rollback**: in each of the four blocks `require_confirmation: false` and `structure_timeframes: [M15, H1]` (versions may stay).

- **RC-1: a 50-pip risk ceiling on the furthest executable leg of every standard XAU plan, and the entry-zone refinement that serves it (owner 2 Dec 2026; Algo Bot + cTrader executor + config; off by default, on for XAU).** The Analysis Engine keeps publishing deep-entry zones (~35 pips wide, invalidation up to 70 pips from the proximal edge); the planner used to build the ladder from the proximal side, widen the stop to the 50-pip floor and snap it to a whole number, so 63% of the 166 plans traded since 3 Nov had a stop above 50 pips (median 57, p90 70) and nothing checked a ceiling on the legs. Now, with `execution.entry_risk.mode: "enforce"` (XAU pack in `instruments.yml`; global default `"off"`): the Algo Bot intersects AE's zone with the part within 50 pips of the invalidation (proximal side cut, interval rounded inward, stop rounded outward, never moved), refuses `risk_capped_entry_zone_unavailable` / `risk_capped_entry_below_minimum_width` (under 30 pips left, never stretched), never chases a quote outside the refined zone (`..._waiting_retest`), builds the 60/20/20 ladder after refinement and refuses the whole plan when a leg would pass the stop (`risk_capped_ladder_unavailable`), no longer widens a standard XAU stop to the floor, skips the whole-number card snap (XAU cards print exact prices when not whole), stamps `entry.max_stop_distance` (new optional plan field, Python + C#), derives `max_slippage_ticks` from the headroom the ceiling leaves, and checks the ceiling after rounding, after the ladder, on the final plan, on receipt, and in the executor immediately before each market submission (`risk_cap_exceeded_at_submission`; a later leg whose re-anchor on L1's real fill would pass the ceiling keeps its declared price). Scalps (40-pip cap), FX, Trendline's single price and manual signals are unchanged. **Production replay** (30 days, 766 standard XAU opportunities, the real planner, baseline vs RC-1, `algo-bot/scripts/rc1_replay.py`): every RC-1 plan is at most 50 pips (baseline 424 of 563 above), no stop moved outward (baseline 454 of 563), the scalp lane is byte-identical, **but the planner admits 150 plans instead of 563** (410 refused `below_minimum_width`: a 50-pip cut of a ~35-pip zone whose stop sits 70 pips out leaves ~15 pips); on the 150 plans both modes admit RC-1 scores +0.262 R against +0.122 R per plan (paired +0.134 R, 95% interval [-0.006, +0.268], not significant; 11.5-day M5 run +0.260 R [+0.084, +0.460]); the arbitration, exposure and candle gates are not replayed. The zone verdict as a function of the 30-pip minimum: 19.6% usable at 30, 46.1% at 20, 62.3% at 15. Tests: `algo-bot/tests/test_rc1_risk_capped_entry.py` (geometry, configuration, real planner, card), `ctrader-engine/tests/RiskCeilingTests.cs`; five older fixtures re-based on the ceiling. Docs: `docs/strategies/rc1-risk-capped-entry.md`. **Deploy**: Algo Bot, the cTrader executor and the config (`execution.yml` + `instruments.yml`, including the host copy in `ansible-library`) together; decide `minimum_entry_zone_width_pips` first if a quarter of today's standard XAU volume is not intended. **Rollback**: `entry_risk.mode: "off"` in the XAU pack (Algo Bot restart), or revert.

- **XAU ladders always enter full volume: three legs 60/20/20, one step apart from L1's real entry (owner 30 Nov 2026; Algo Bot + cTrader executor).** Since #921 (in-zone market L1) the executor dropped legs: L1 filled at market a few cents off its planned price, so L2 sat under the 1.00 minimum spacing from L1's real fill and the ZL-1 guard skipped it with its 20% (`leg_price_collides_with_sibling`; also `limit_leg_marketable`): 5 XAU plans 26-30 Nov lost L2 (one L2 and L3), e.g. Key Level BUY 30 Nov, L1 filled 3663.98, L2 3663.00 skipped. Two more plans were built with two legs at 60/40 because the zone left beyond the live quote held only two prices. Now: (1) Algo Bot: a non-scalp XAU Auto ladder is always three legs, 60/20/20, one price step apart from L1 toward the stop; the published zone no longer limits the legs (L3 may lie beyond its far edge; the zone is not widened and the stop never moves). (2) Executor: for a ladder that declares its leg spacing (the XAU non-scalp ladder), after L1 entered at market the later entry legs keep their declared distance from L1's real fill (shifted by L1's slippage, never past the stop), and an entry leg is never dropped: one the price has already passed fills at market, one near a sibling is still placed. The risk leg and every other ladder keep the ZL-1 guard. Tests: `algo-bot/tests/test_zl1_ladder_and_zone_width.py`, `test_x3_auto_ladder_ratios.py` (254 OK), `ctrader-engine/tests/LadderRuntimeTests.cs` (147 OK). **Deploy**: Algo Bot and the cTrader executor. Rollback: revert.

- **CRT v4: a reachable entry zone, the CRT objective, candle 2's close rule, M15 + H1 anchors (owner 26 Nov 2026; Analysis Engine, live on demo).** `entry_model: reclaim_leg` (new default): the entry zone is the reclaim leg, from the swept edge to the structure-shift close, fitted with the instrument stop budget (`StopBudget.Fit`, deep entry, stop never moved) then cut to `entry_max_width_price`, refused below the instrument minimum entry zone by CRT itself (never stretched); the objective is always the opposite anchor edge with room and RR on the effective risk (FVG/OB v12 rule), 50% and the nearest swing published as evidence only; the anchor range is published as the structure on the anchor frame with `structure_close_buffer_atr: 0.0`, so a close beyond the swept edge withdraws the opportunity, and a candle 2 already closed outside is refused; expiry at most 4 h and `expiry_after_candle2_periods` (M15 3, H1 3) after candle 2. Anchors on M15 and H1 (`structure_timeframes`; M5/M1 refused), one thesis across frames (higher timeframe kept, `duplicate_thesis`). Keys renamed with aliases: `minimum_range_atr` (`minimum_h1_range_atr`), `sweep_window_periods` (`sweep_window_h1_periods`). The engine now injects CRT's `execution_pip_size`, `deep_entry_minimum_width_pips` and `entry_zone_minimum_width_pips`. Replay: XAU 0 -> 9 setups (zones 32-50 pips, stops 70; labelled 5 filled, live -0.63 R); FX 34 -> 4 (mostly `reward_risk_below_minimum` on the FX stop floor). `entry_model: reclaim_retest` + `structure_timeframes: [H1]` replays byte-identical to v3 on all ten bar sets. **Finding**: 19 of 26 production FX CRT entry bands since 17 Nov were reached before expiry, yet none became a plan: 2 reached the trigger and were refused by owner rules (opposing structure, FX no-opposite), 10 were only ever suppressed by the per-symbol arbitration, 10 were arbitration winners at times with no execution-check line, 6 have no arbitration record; the FX blocker is in the Algo Bot, not addressed here. Tests: `internal/strategy/crt/crt_v4_test.go`. **Deploy**: Analysis Engine (`crt.version: v4`). **Rollback**: `entry_model: reclaim_retest` + `structure_timeframes: [H1]`, or revert.

- **KL15: XAU Key Level v14 trades confirmed reactions at MAJOR levels without requiring a sweep (owner 25 Nov 2026; Analysis Engine, live on demo).** New `key_level.major_sweep_mode` (read only with `level_model: major`): `required` (the `analysis.yml` default) is v13 exactly; XAU sets `optional`, so a confirmed M5 reaction at a level the major book calls MAJOR publishes whether or not it swept, with the stop beyond the band's far edge plus `invalidation_buffer_atr` (the existing `ReactionAnchoredInvalidation` result) and the unchanged stop budget (50-70 pips, deep-entry fit). Minor levels stay untraded; `require_reaction_sweep` still governs the swing model (FX). Under `optional` every candidate carries exactly one of `key_level_reaction_swept` / `key_level_reaction_unswept` and the quality measure `kl_reaction_swept`; new `strategy_feature{strategy="key_level", feature="reaction_sweep", value=swept|unswept}` once per created opportunity. Version v14 (ids change once). Replay on the four KL14 XAU bar sets: setups 8 -> 60 (Sep), 0 -> 0 (13 Nov), 2 -> 12 (17 Nov), 1 -> 21 (25 Nov dump); labelled: swept 9 at +0.33 R, unswept 67 at -0.16 R (mixed by set: -0.23 / -0.63 / +0.31); every stop 70 pips. `required` is byte-identical to v13 on all four sets and FX Key Level to master. Tests: `internal/replaycapture/key_level_sweep_mode_test.go`; the KL13 tests are pinned to `required`. **Deploy**: Analysis Engine (`key_level.version: v14`). **Rollback**: XAU `major_sweep_mode: required`. Judge on v14's own live trades, swept vs unswept.

- **KL14: XAU Key Level attribution (read-only study; nothing in strategies, configuration, execution or schemas changed).** New `klstudy attribution` (the same captures through pinned `cmd/replay` builds, setups added and removed per step) and `klstudy funnel` (v13's refusal funnel and the v13 class of every v12 setup, from the strategy's own major book) in `analysis-engine/cmd/klstudy`; new `algo-bot/scripts/kl_attribution.py` (`trades`: per-trade attribution of every closed XAU algo_auto Key Level trade from production, read-only; `label`: forward labels of the replayed setups; `--selftest` in CI). Result (`docs/strategies/key_level-kl14-attribution.md`): R4, neither the v9 role nor the v10 confirmation lowers labelled expectancy by 0.15 R on two of four bar sets, and the live decline already starts with v7 (deep entry, 6 Nov), which the bars do not reproduce either; R5 keep, v13's sparsity is selection (198 of 327 dropped v12 setups are at levels not in the major book, 87 at major levels with no M5 reaction, 42 minor). No deploy.

- **XAU zone setups enter at market once price is already inside the zone (owner 25 Nov 2026; Algo Bot).** Production XAU FVG SELL, zone 3535.24-3538.33 (30.9 pips) from the Analysis Engine, confirmed with the bid already at 3536.67: the ladder started at the live quote and rested 3537.00 (0.07) / 3538.00 (0.05) as limits above the market, so it waited for price to come back. Now, for a non-scalp XAU zone entry with the quote inside the published zone, L1 is a market order at the live quote and the deeper legs rest as limits one price step (1.00) apart toward the far edge of the same zone (`market_with_limit_scale`, the route Key Level already uses; the executor is unchanged). The 60/20/20 split, leg spacing, risk leg, stop and the 30-pip zone minimum are unchanged; with price outside the zone the ladder still rests at the zone's own edge. On the 25 Nov trade: L1 market 3536.67, L2 limit 3537.67. Tests: `algo-bot/tests/test_zl1_ladder_and_zone_width.py`. **Deploy**: Algo Bot only. Rollback: `execution.entry.inside_zone_market_entry_enabled: false` (this also stops snapping an in-zone limit anchor to the quote) or revert.

- **PR-FEED1: the cTrader feed backfills by bar count and pages until the window is full (`ctrader-engine` only).** Startup used one `ProtoOAGetTrendbarsReq` per timeframe over `now − backfill_bars × period`, a calendar span: a Monday-morning or post-holiday restart stored a few hours of M1 (about 180 bars on Monday 01:00 UTC) and M5 lost about 30% whenever the span crossed a weekend, with no warning. Now (`TrendbarBackfill`) each timeframe steps back from now in windows of about 3,000 bars (never under 4 days, never over 35; `TimeframeCodec.HistoryWindow`; Spotware publishes no per-period span table), each request with `count` set (bars back from `toTimestamp`), and continues just before the earliest bar returned until `backfill_bars` closed bars are collected, `max_backfill_requests_per_tf` requests are used, or two consecutive empty windows show there is no more history; bars are de-duplicated, the forming bar is dropped, and writes stay oldest to newest. cTrader.OpenAPI.Net 1.4.4 has `ProtoOAGetTrendbarsReq.count` but not `ProtoOAGetTrendbarsRes.hasMore`, so a page is continued whatever its length (no package upgrade). Historical requests are spaced 250 ms apart (Spotware: 5 per second per connection). Reconnect fetches the gap after the last stored bar, paged, publishing each bar as before; if the series then holds fewer than the window, the full window is collected and the missing older bars are written silently. Startup stays silent. New: per-timeframe log line (target, requests, received, written, held, earliest, latest, stop), `ctrader-feed WARNING backfill_short <SYMBOL> <TF> written=<n> target=<n>` when short, and the Redis hash `feed:backfill:<SYMBOL>:<TF>` (`docs/redis-contract.md`; monitoring only). Config: `runtime.feed.backfill_bars` is now documented as a bar count; new optional `runtime.feed.max_backfill_requests_per_tf` (default 20, 1-200; a host config without it still starts); `backfill_bars` below 1 now refuses to start. The live subscription and closed-bar path are unchanged. Tests: `ctrader-engine/tests/TrendbarBackfillTests.cs`. **Deploy**: `ctrader-engine` only; then read the startup log and `HGETALL feed:backfill:XAU:M1` (and the other timeframes): `written` 2,000 or a `backfill_short` warning. Rollback: revert.

- **TradingView README brought up to date with Price Action v2.27 (docs only).** Install points to the colour packs and has the right menu name (Canvas); a *Performance (free plans)* section documents `calc_bars_count = 2000` and the `Free plan (fast)` limits (iBSL / iSSL off, 30 zones, 12 pools, 150-bar key level window); the Settings section lists every input in dialog order with defaults (the non-existent `External swing publication` input is gone; `Performance`, `Maximum BOS/CHoCH events`, colour scheme, theme and candle inputs added); key-level and volume-profile captions show the v2.27 row format; the key-level text says what the engine's Key Level v13 actually trades (FX walks these swing levels with its own rules, XAU its own major-level book; `Selective (v7 preview)` was never adopted); colours are described as the default scheme; theme-aware rail colours, new limits and the v2.27 status (run by the owner on XAUUSD M15, not profiled).

- **Pine v2.27: Smart annotation rail for the Price Action right-edge labels (rendering only; not compiled or run in TradingView).** The right-edge column is split into collection, layout and rendering. `f_reg` now records structured fields per annotation (price, short name, badge, price text, colour, priority, tooltip, category, tier); the v2.26 caption is kept only for the Legacy mode. Layout runs once on the last bar: one price sort; groups only within one colour family (key levels, POC/VAH/VAL, pools, iBSL/iSSL and EQ are the neutral family; PROT, DEV, zones and Asia keep their colours) and with a bounded span (less than one row from the previous member, at most two rows from the top member, at most four rows), so chains of near neighbours no longer merge into one cluster; a tier-weighted, order-preserving placement (pool-adjacent-violators) that counts multi-row heights; thin connectors for labels more than half a row from their price (at most 8); a budget of 20 labels (Compact 14) that hides only low-priority tier-3 groups without a price and lists them in a neighbour's tooltip. Rows read `KL ×3    3548.04`, `POC      3549.67`, `PROT`, `FVG · T` in a monospace column on a matte background. New input `Right-edge labels` (Smart default / Compact / Legacy (v2.26)); zone captions inside boxes now need a box tall enough for the selected text scale (Legacy keeps v2.26). Market structure, zones, liquidity, key levels, volume profile, premium/discount, sessions and alert conditions are untouched. Offline reference model and 16 layout fixtures: `tradingview/tests/annotation_rail_ref.py`, `tradingview/tests/test_annotation_rail.py`. Colour schemes: new inputs `Colour scheme` (ApexVoid default, Classic, Colorblind safe, Ocean, Muted, Custom) and `Chart theme` (Auto reads `chart.bg_color`, or Dark / Light); each scheme has a dark and a light variant with every colour at least 4.5:1 against `#131722` / white, and caption text, rail backgrounds and text outlines follow the theme. ApexVoid on a dark chart is exactly the v2.26 palette; a per-category colour changed in the inputs always overrides the scheme for that category, inputs left at their defaults follow the scheme, and `Custom` uses every input as set. New `Candle colours` (Off / Scheme default / Neutral / Structure bias) recolours the chart's candles with `barcolor()` from the scheme's candle colours (at least 3:1 against `#0F1117` / white), graphite / slate, or the existing external bias (with-bias candles in colour, counter-bias grey); `Up candle colour` / `Down candle colour` override the scheme's. Palettes, contrast tables and matching TradingView candle / background settings: `tradingview/COLOR_SCHEMES.md`; 14 ready-made chart colour packs (8 dark, 6 light; canvas, candles and indicator settings, each contrast-checked on its own background): `tradingview/CHART_THEMES.md`. Rollback: `Right-edge labels` = Legacy (v2.26) and `Colour scheme` = Custom, or revert.

- **Owner DM command `/strategy_funnel [SYMBOL] [week|month|last week|last month|days]` (Algo Bot, read-only).** For each strategy, the setups published in the period and how far each got, counted once: trades (a TradePlan snapshot exists), closed trades, win rate and net R (`auto_trade_results.net_r`, `algo_auto` only), plus totals, the not-tradable count (`analysis_shadow_decisions`) and a totals line for the period before (last week, the previous month or the previous N days). Weeks start Monday 00:00 and months on the 1st in the bot's timezone, as in `/trade_stats`; default is this week, `N`/`Nd` is a rolling window of 1-60 days. Setups refused by the admission rules, expired or invalidated are shown together: their reasons are only in the Algo Bot file logs, so the command cannot split them. Two read-only queries over existing tables (about 1 s each on production); no schema or behaviour change. Tests: `algo-bot/tests/test_strategy_funnel.py`. **Deploy**: Algo Bot only. The Telegram command menu refreshes at startup.

- **TradingView: new companion indicator ApexVoid | Price Geometry v1.0 (`tradingview/apexvoid_price_geometry.pine`, chart-side only).** Major ascending support and descending resistance trendlines through two confirmed significant swings (`L(t) = P1 + m·(t − B1)`, arithmetic), validated against every closed bar since the first anchor (no confirmed close beyond the break tolerance, no wick deeper than 0.5 ATR, real displacement between the anchors), independent touches, a `Candidate → Active → Broken / Retired` lifecycle with stable anchors, and one parallel price channel through an actual opposing swing (`C(t) = L(t) + d`, never widened; a later close beyond it is a breach). Closed-bar only, no `request.*`, bounded searches and objects. The rules are mirrored by an offline reference model with 38 fixtures (`tradingview/tests/`); **the Pine source was not compiled or run in TradingView in this repository.** Price Action, the engines and the bot are unchanged. Documentation: `tradingview/README.md`.

- **KL13: Key Level v13 trades only MAJOR levels on XAU (owner rule 25 Nov 2026; Analysis Engine).** New `key_level.level_model` (`swing` = v12 exactly, the default and the FX setting) and `key_level.major` block in `config/analysis.yml`; XAU sets `level_model: major` in its instrument overrides (`applyKeyLevelOverrides`). Under `major` Key Level walks its own major-level book (`internal/strategy/keylevel/major.go`): swing clusters per frame priced at their median, finalized session levels (PDH/PDL/PWH/PWL/Asia/London, from `AvailableAt`), $50/$100 handles; facts on each level's own frame (reactions with a departure of 1 H1 ATR within 12 bars, span, largest departure, held flip, intact, session names, round class, HTF zone); MAJOR = intact and S, R, W or F; merged across sources by priority (session > round > swing H1 > M15 > M5), never averaged; a strength score orders candidates (never a gate). Every per-level step after selection is v12's (role, widening, M5 reaction, `require_reaction_sweep` on the major band, stop, stop budget, target, expiry). A minor level that would have published is counted `strategy_refused{reason="minor_level"}`; new feature counter `kl_major_levels_in_book{source}`; evidence `kl_major_*`, `kl_level_source_*`, `kl_session_*` and `kl_*` quality measures. **Replay on production XAU bars (13-25 Nov): v12 143 setups, v13 2; 14-21 Sep (recovered capture): v12 127, v13 8. FX Key Level, XAU with the override removed and every other strategy are identical to v12 apart from the version in the ids.** Diagnostic `cmd/klstudy` on the 212 closed XAU Key Level trades since 30 Sep: November major +0.26 R per trade (n 18) vs minor -0.44 (n 45); October (H1 and sessions only) major -0.18 (14 with net R) vs minor +0.28 (24); the pre-registered rule (major worse in both September and November) is not met; samples are small, no edge is claimed (`docs/strategies/key_level.md`). Tests: `internal/strategy/keylevel/major_test.go`, `internal/replaycapture/key_level_major_test.go` (real XAU fixtures `key_level_major_xau_2026-11-17.json` and the Q2 fixture), Q2 tests pinned to `level_model: swing`. **Deploy**: Analysis Engine only (`key_level.version: v13`; ids change once), live on demo after merge. **Rollback**: delete the XAU `level_model` line in `config/instruments.yml`. Re-check on v13's own demo trades only (net R, stop rate before 1R).

- **XAU Auto Algo ladder back to 60/20/20, and every TP level books a partial (owner 25 Nov 2026; Algo Bot config + executor).** (1) `execution.xau_ladder.auto_ratios` is deleted from `config/execution.yml`: the Auto Algo XAU ladder splits 60% / 20% / 20% again (60/40 over two prices), the same as Manual /algo, ending the X3 20/20/60 split (#903) that gave 0.02 / 0.02 / 0.08 on a 0.12-lot plan on 25 Nov. No code change: without the key the Auto path uses the default split and the default volume fitting. (2) The executor sizes each TP partial with `VolumePlanner.PlanTargetShare`: the filled remainder is apportioned across the remaining targets by their close ratios in broker steps (largest remainder, nothing lost to rounding), every target gets at least the broker minimum while the volume allows one for each, and otherwise the earliest targets book first with a minimum always kept for the final target. XAU at 40/20/20/20: 0.12 lots books 0.05 / 0.02 / 0.02 / 0.03 (was 0.04 / 0.02 / 0.03 / 0.03), 0.04 books 0.01 each (was 0 / 0 / 0.02 / 0.02), 0.02 books 0.01 at TP1 and 0.01 at TP4 (was nothing until TP4). The 7 Aug two-step floor is removed; the skip log reason is now `volume_reserved_for_final_target`. Shallow-first leg allocation, stops, BE and trailing are unchanged. Tests: `ctrader-engine/tests/TpPartialShareTests.cs`, `algo-bot/tests/test_x3_auto_ladder_ratios.py` (shipped config is back on 60/20/20). **Deploy**: Algo Bot (config) and the cTrader executor; plans already open keep their declared legs, their TP partials use the new sizing once the executor restarts. Rollback: put `auto_ratios` back (`"3": [0.2, 0.2, 0.6]`, `"2": [0.4, 0.6]`) / revert the executor commit.

- **Pine v2.26: one volume profile, computed on the last bar from chart bars (not measured in TradingView).** The v2.20 to v2.25 profile accumulated `request.security_lower_tf` intrabars on every bar and kept completed profiles and naked POCs; with the rest of the indicator it kept hitting `RE10110` (0.5 s) on XAUUSD M15. v2.26 draws a single profile of the current period (Auto: session <=5m, day 10-30m, week 1-2h, month 3-4h, quarter 1D+) built on the last bar from at most 480 chart bars, each bar's tick volume spread evenly over its range: no lower-timeframe request, no per-bar accumulation, no stored history. POC, VAH, VAL and the value-area rule are unchanged; removed: naked POCs, completed-profile history and the inputs `Show naked POCs`, `Manual: intrabar timeframe`, `Manual: profiles drawn`. Rollback: revert.
- **Auto Algo: a same-direction add is sized on equity, not 60% of it (owner 2026-11-24).** When another plan of the symbol was pending (a resting limit order) or open in the same direction, the new plan's `effective_risk_multiplier` was multiplied by `risk.position_limits.same_direction_stack_size_fraction` (0.6), so the add entered with 60% of its volume, on a single leg. The fraction is now 1.0: the add is sized from equity exactly like a plan with nothing else active. Unchanged: whether an add is admitted at all (non-scalps need every open plan to have booked TP2 and a Tier A candidate; scalps stack freely), the single-leg entry of an add, and the instrument group count / cumulative risk limits. Risk to know: two same-direction plans now carry two full-size risks. Rollback: set the fraction back to 0.6 (config only; the analysis engine and executor are unaffected, the Algo Bot reads it at start).
- **Pine v2.25: the volume profile stays on in every mode and is accumulated on the last 900 bars only (not measured in TradingView).** v2.23's `Free plan (fast)` had switched it off; it is back. The profile needs only the developing period plus the completed periods drawn or kept as naked POCs, so older bars now do no volume-profile work (900 bars = 9 days on 15m, 37 on 1h, 150 on 4h, 3 on 5m). Periods, intrabar timeframes, rows, POC and value-area rules are unchanged. Rollback: revert.
- **Pine v2.24: `calc_bars_count = 2000` (fourth `RE10110` fix; not measured in TradingView).** v2.21 to v2.23 only shortened the last bar and the error persisted on XAUUSD M15 (desktop, Pine Editor), so the 0.5 s is probably spent across the whole loaded history (every bar runs the structure, pool, zone and session logic; the volume profile added a lower-timeframe request per bar in v2.20, when the error first appeared). The script now calculates only the last 2,000 bars; every window it uses is at most 800 bars and objects are drawn at most 250 bars back. Rollback: revert, or delete `calc_bars_count`.
- **Pine v2.23: `Performance` input, default `Free plan (fast)` (third `RE10110` fix; not measured in TradingView).** v2.21 and v2.22 trimmed individual blocks and AV PA still raised "the script takes too long to execute" (0.5 s) on XAUUSD M15, so the last bar is now bounded by configuration: `Free plan (fast)` turns off the volume profile and the iBSL / iSSL markers, retains at most 30 zones and 12 liquidity pools and caps the key level window at 150 bars; `Full` restores the configured values (needs a plan with a longer limit). Structure, BOS / CHoCH, pools, zones and alerts are unchanged. Rollback: revert the PR, or set `Performance` to `Full`.
- **Pine v2.22: second fix for `RE10110` ("the script takes too long to execute", 0.5 s) on AV PA v2.21, XAUUSD M15 (not measured in TradingView, which is the only compiler; no output change).** The v2.21 volume-profile change was not the (only) cause. Removed from the last bar and event bars: the analytical-POI, actionable-POI and POI-barrier passes (loops over every retained zone, two nested) whose results nothing has read since the panel went in v2.19 (and the unused `Actionable POI distance` input); the POI qualification now walks the symmetric overlap relation once per pair of zones instead of twice per zone (once inline, once in `f_poiPath`); `f_pullbackOk` shares one running high / low table per pivot across its equal-high / equal-low candidates instead of re-walking up to 750 bars per candidate (up to 80 candidates). Zones, POIs, pools, captions and alerts are unchanged. If it persists: `Display profile` Minimal, then features off one by one (or TradingView's Profiler) and report which clears it. Rollback: revert the PR.
- **Q4: Break & Retest finds its broken structure on M5, M15 and H1, the retest on M5 (v4; owner rule 23 Nov 2026).** `config/analysis.yml` `break_retest`: `version: v4`, `structure_timeframes: [M5, M15, H1]`, `require_confirmation: true`, `structure_close_buffer_atr: 0.1`. The reference (level or line), its break and acceptance, the protected structure and the opposing target are read on each frame's closed bars (the `_bars` lookbacks count that frame's bars); the retest, its rejection, the stop (beyond the M5 retest extreme and the protected structure, plus the M5 ATR buffer) and the entry are read on M5, from the first M5 bar opening after the acceptance bar closed (no look-ahead). The retest window (`retest_max_bars`) and the confirmation freshness (`confirmation_max_age_bars`) are counted in structure-frame bars converted to time; the touch-to-rejection window stays M5 bars. **A bare retest touch no longer publishes** (the strategy's own `require_confirmation` overrides the global false: 33 of the 37 v3 setups in the replay were bare touches). One candidate per thesis across frames (higher frame, then stars, then the nearer entry); the published `structure` is the retest band on its own frame (`structure_timeframe`, evidence `structure_tf_m5|m15|h1`) and a close of that frame beyond its far edge by more than 0.1 ATRs withdraws it. Counters `strategy_refused{break_retest, structure_timeframe, reason}` (`no_m5_reaction`, the unpublished-retest reasons, `duplicate_thesis`) and `strategy_published`. **Replay on XAU, EURUSD, GBPUSD, USDJPY, GBPJPY (2,000 bars per timeframe): v3 37 setups, v4 28 (M5 21, M15 7, H1 0); with `[M5]` and `require_confirmation: false` v4 reproduces v3 exactly (37 of 37); all 4 v3 setups that had a rejection are published again identically; XAU publishes nothing in v3 or v4 (stop envelope, no opposing structure); H1 publishes nothing (18 H1 episodes read and refused).** Real-bar regression (EURUSD 17 Nov): v3's bare touch of the 08:25 SELL is replaced by the M15 reading of the same retest at 08:35 (entry 1.10042-1.10063, stop 1.10142). Execution, sizing, ladders, exposure and the instrument stop envelope are unchanged; the Algo Bot scope profile (observed timeframe M5) is unchanged. Tests: `internal/replaycapture/break_retest_multi_tf_test.go` (each published frame, H1 read and refused with reasons, unlisted frame, one candidate per thesis, v3 bare-touch regression, no M5 reaction, no look-ahead, mirrored BUY/SELL, XAU refusals), `internal/strategy/breakretest/multi_tf_test.go`, `internal/engine/structure_close_buffer_test.go`, `internal/opportunity/structure_close_any_strategy_test.go`. **Deploy**: analysis engine with `break_retest.version: v4` in the loaded config (the registry rejects a candidate whose version differs); opportunity ids change once. Rollback: revert the PR (v3), or, without a deploy, `require_confirmation: false` and `structure_timeframes: [M5]` (version stays v4).
- **Q3: Flip Zone finds its flip zones on M5, M15 and H1; an M5 rejection is required (v6; owner rule 23 Nov 2026).** `structure_timeframes: [M5, M15, H1]`: the flip level, its accepted break and the zone are read on each frame (age, strength, relevance and the structure close in that frame's bars and ATR); the retest rejection, the stop (far edge or M5 reaction extreme, plus `invalidation_buffer_atr` M5 ATRs) and the entry stay on M5, and a rejection must be at or after the first M5 bar opening once the bar that completed the zone has closed (no look-ahead). `require_confirmation: true` is the strategy's own switch and overrides the global `analysis.require_candle_confirmation: false`: **a bare touch of a flip zone no longer publishes** (64 of the 70 v5 setups in the replay were bare touches). One candidate per flip-level thesis across frames (higher frame, then stars, then the nearer entry); the published `structure` is the zone on its own frame (`structure_timeframe`, evidence `structure_tf_m5|m15|h1`) and a close of that frame beyond its far edge by more than `structure_close_buffer_atr` (0.1) ATRs withdraws it. New counters `strategy_refused{strategy, structure_timeframe, reason}` (`no_m5_reaction`, `both_sides_confirmed`, `duplicate_thesis`) and `strategy_published{strategy, structure_tf}` (counted for every strategy). The engine's structure-close rule is now configured by any strategy's own `structure_close_buffer_atr`. **Replay on XAU, EURUSD, GBPUSD, USDJPY, GBPJPY (2,000 bars per timeframe): v5 published 70 Flip Zone setups, v6 15 (XAU 8 to 2, EURUSD 6 to 2, GBPUSD 20 to 3, USDJPY 21 to 5, GBPJPY 15 to 3); the 6 v5 setups with a rejection are all published again with the identical entry and stop, the 7 setups v6 adds are all M15 or H1 zones (3 on H1); every other strategy is unchanged.** Real XAU regression bars (18 Nov): the v5 bare touch of 23:10 UTC is replaced by the confirmed M15 reading of the same zone at 23:25 (stop 3727.17 to 3727.10). Flip Zone's volume falls to about a fifth of v5; no edge is claimed (15 setups). Execution, sizing, ladders, exposure and the instrument stop envelope are unchanged. Tests: `internal/replaycapture/flip_zone_multi_tf_test.go` (each listed frame publishes, an unlisted frame does not, no M5 reaction no setup, no look-ahead, bare-touch regression, mirrored BUY/SELL), `internal/strategy/flipzone/multi_tf_test.go`, `internal/engine/structure_close_buffer_test.go`, `internal/opportunity/structure_close_any_strategy_test.go`. **Deploy**: Algo Bot is unaffected; deploy the analysis engine with `config/analysis.yml` carrying `flip_zone.version: v6` (the registry rejects a candidate whose version differs from the configured one); opportunity ids change once. Rollback: revert the PR (v5); or, without a deploy, `flip_zone.require_confirmation: false` restores bare touches and `structure_timeframes: [M5]` restores the M5-only reading (the version must stay v6).

- **FX1 part A: FX risks 2% per trade (it was about 3% and rising), via the planner and a live JPY pip value (Algo Bot + executor).** Cause: `EffectiveInstrument` had no `sizing` attribute, so `pack_risk_sizing` never saw any pack's `sizing` block (FX 2%, XAU 5%: owner decision 2026-11-06) and every plan was `equity_table`; the executor applies `risk_multiplier` 1.5 on that lane. Measured on production FX groups since 4 Nov: median risk $21 (EURUSD, 3.0% of a $708 account), $26 (GBPUSD, 3.7%), $20 (USDJPY, 2.8%), $23 (GBPJPY, 3.2%), and it rose as equity fell because the table is lots by equity bracket. Fix: the instrument exposes `sizing`; FX plans are `sizing.mode: risk` at 2.0%; the executor derives a JPY-quoted pair's pip value from the live USDJPY quote (`PipValue.JpyQuotedUsdPerLot`), the configured value being the fallback only (GBPJPY's 7.0 was 11% too high at USDJPY 159 and is now 6.28). **XAU is byte-identical**: its pack declares `sizing.apply: false` and keeps the equity table; the 6 Nov XAU rule has never been in force either and enabling it is a separate owner decision.
  - **Tests**: C# `FxRiskSizingTests` (4 pairs x 5 equities x 4 stops: realised risk <= 2% and at most one lot step below, 1.8-2.1% wherever a step is small; the equity-table lane risks 2.4% at $708; pip value follows the live rate); Python `test_fx1_sizing` (every FX pack exposes the rule; XAU applies none; a real production EURUSD plan is `risk` at 2.0%; an XAU plan is unchanged). **Deploy**: Algo Bot (planner) and the executor (pip value). Order: either first; until both are live nothing changes more than before. Rollback: remove `sizing:` from the FX packs (or set `apply: false`).

- **FX2 parts 2 and 3: USDJPY Key Level evaluated, no rule fired, nothing changed; five owner-decision tables reported (no code, no config).** The pre-registered USDJPY Key Level rule needed ambiguous-role (or unswept) trades to lose >= 3R (n >= 8) **and** the explicit-role (or swept) trades to be >= 0 with n >= 5. Ambiguous-role: n 20, -7.40R, but explicit-role: n 2, -1.99R; unswept: n 10, -5.95R, but swept: n 12, **-3.45R**. Neither holds, so no `require_explicit_role` / `require_reaction_sweep` is set on USDJPY (the loss is broad, not concentrated in the evidence the siblings filter on). EURUSD Key Level since its 6 Nov override: 8 trades, +3.33R (the owner's review point is about 100). Owner-decision tables (FVG prior sweep, FVG candle confirmation, Supply Demand before/after the 18 Nov deploy, sessions, losing cells) are in the PR description. **Deploy**: nothing.

- **Q0: shared plumbing for "setups on M5, M15 and H1; M1 is execution only" (Analysis Engine; owner rule 23 Nov 2026; no strategy behaviour change).** `strategyutil.ParseStructureTimeframes(params, allowed)` (ordered, distinct; M1 always refused; anything outside the strategy's own set refused), `ParseRequireConfirmation(params, global)` (a strategy's own `require_confirmation` over the global `analysis.require_candle_confirmation`), `PreferHigherTimeframe` (higher timeframe, then stars, then the nearer entry; it never filters). The structure-close buffer (`engine.strategyBreakBufferATR`) is open to every strategy through its own `structure_close_buffer_atr` (absent = no rule); order block and Key Level are unchanged, and the shipped configuration still declares it for them only. New `test/architecture`: no strategy's `RequiredTimeframes` contains M1 and no strategy package reads `market.M1` outside an `execution*.go` file; Impulse Pullback is the single named exception until PR-Q11 (the test fails if the exception outlives its violation). **Proof**: a replay of production XAU, EURUSD, GBPUSD, USDJPY and GBPJPY bars (23 Nov, 4 x 2,000 bars each) discovers byte-identical opportunity envelopes on this branch and on master (314, 787, 896, 998 and 680). **Deploy**: Analysis Engine only; nothing observable changes. **Rollback**: revert.

- **Q2: Key Level v12 finds levels on M5, M15 and H1 (Analysis Engine; owner rule 23 Nov 2026).** `config/analysis.yml` `key_level`: `version: v12`, `structure_timeframes: [M5, M15, H1]`, `require_confirmation: true`. Each frame's `SwingLevels` give the level, its touches, role, the moment it became known and its band (floored at `proximal_band_atr` of that frame's ATR); the touch, the reaction, the stop and the entry are read on M5, no earlier than the first M5 bar after the level's frame bar closed. A confirming M5 reaction is required (a bare touch no longer publishes, overriding the global `require_candle_confirmation: false`). One candidate per level thesis across frames (higher timeframe, then stars, then the nearer entry), then the existing highest-stars-nearest-level rule. `structure.timeframe` / `structure_timeframe` are the level's frame, evidence `structure_tf_m5|m15|h1`, and a close of that frame beyond the band's far edge withdraws the opportunity. New counters `strategy_published{strategy,structure_tf}` (every strategy) and `strategy_refused{key_level, no_m5_reaction|both_sides_confirmed|duplicate_thesis}`. Replay on production bars (23 Nov): XAU 126 -> 151 setups (M5 117, M15 34, H1 0; 116 of 126 identical, 7 re-read off a higher band, 3 dropped; M15 setups all sit at the 70-pip cap); 21 of the 23 production XAU Key Level trades since 12 Nov are unchanged. **Tests**: real-bar fixtures (XAU 13 Nov, GBPUSD 13 Nov): a setup on each listed frame publishes, one found only on an unlisted frame does not, no M5 reaction no setup, no look-ahead, mirrored BUY/SELL, the v11 loser (13 Nov 11:20 SELL) still taken off the M15 band with the same stop; duplicate-thesis order, known-from conversion, config parsing. **Deploy**: Analysis Engine only; opportunity ids of Key Level change. **Rollback**: `structure_timeframes: [M5]`, `require_confirmation: false` and version v11 values restore the old behaviour (or revert).

- **Root card: the "Structure:" and "Order zone:" lines are removed entirely (Algo Bot, display only; owner request 23 Nov 2026).** #897 had limited them to the zone family (supply, demand, order block, FVG); some setups still showed a structure line, so the renderer (`setup_card.structure_lines`, `STRUCTURE_LINE_STRATEGIES`) and its test are deleted and no strategy prints one. The `structure` block Go publishes is still parsed and carried on the match (`structure_timeframe/low/high/formed_at`) but nothing reads it. No trading logic, config or contract change. **Deploy**: Algo Bot only.

- **X4: a risk-free XAU group stops blocking its direction (Algo Bot; owner decision 23 Nov 2026, PR-X0 rule D5).** `config/instruments.yml` `xau_fixed_4r_v1` `same_direction.risk_free_groups_count: false`. **Risk-free means TP2 booked, not TP1**: the PR-X0 premise that the executor "already ignores a TP1-booked plan" is wrong in the code (`HasBlockingSameDirectionLivePlan` skips a group at `HighestBookedTargetIndex >= 1`; the index is 0 after TP1 and 1 after TP2, and Python's own `same_direction_active_before_tp2` gate unlocks at the same point), so the rule is aligned to TP2 (owner confirmed 23 Nov) and Python never admits a plan the executor would reject. A group is risk-free when TP2 is booked **and** its live stop leaves at most the break-even buffer (`be_buffer_ticks` ticks over the remaining lots) of remaining risk; a missing risk or booking keeps counting it, the same thesis still blocks a duplicate, FX packs are unchanged. The live projection already carried both facts (risk from `CurrentStop` and the open legs, `HighestBookedTargetIndex` from the runtime state; cancelled legs after the first target do not add risk). **PR-X0 could not classify a single refusal** because the live path (`reserve_group_slot`) recorded no blockers; refusals now carry `existing_groups` (`plan_id`, `highest_booked_target_index`, `risk_amount`, `stop_price`, `entry_reference`, `counted`) and `skipped_risk_free_plan_ids`. Counter `same_direction_risk_free_skipped{symbol}`. **Deploy**: Algo Bot only; the executor is unchanged. **Rollback**: delete the key. **Re-check**: re-run `xau_review_replay.py` M3 after about 15 classified refusals; keep the switch unless labelled refused setups are negative in both halves.
- **X3: the Auto Algo XAU ladder splits its volume 20/20/60 (40/60 over two prices) (Algo Bot; owner decision 23 Nov 2026, PR-X0 rule D4 = Vc).** New `execution.xau_ladder.auto_ratios` (`3: [0.2, 0.2, 0.6]`, `2: [0.4, 0.6]`), validated at configuration load (keys 2 and 3, each of that length, positive, summing to 1: an invalid value fails loading). Prices, the 1.00 step, spacing, `spread_across_zone: false`, the risk leg, the stop and the targets are unchanged; Manual `/algo` (`manual_plan.py`), scalps, FX and Trendline single-price keep their splits (their plans are byte-identical, tested). When the equity-sized volume cannot fill three legs the Auto ladder now keeps the DEEP legs (L2 + L3 at 40/60, then L3 alone; a dropped market L1 turns `market_with_limit_scale` into a `limit_ladder`), where the old rule dropped the deepest. The executor needed no change: it already splits by each plan's declared ratios and gives the rounding remainder to the last (largest) slice; C# `VcLadderSplitTests` pin 0.10 lot = 0.02/0.02/0.06 and 0.03 lot = 0.01 x 3 (the broker minimum wins) from `contracts/autotrade/xau-ladder-spec.json`. Counter `xau_ladder_ratio_profile{profile=auto_vc|default}`. **Deploy**: Algo Bot only (repo `config/` is the production configuration). **Rollback**: delete `auto_ratios`. **Re-check**: the choice rests on 13 zone trades and +0.05 R_v0 per trade (V0 -0.25, Vc +0.37); re-run `xau_review_replay.py` M2 at about 40 post-deploy zone trades and roll back if Vc's live expectancy is below the pre-deploy V0 replay in both halves. **Known gap in the replay**: the executor closes each target shallow-leg-first (`AllocateShallowFirstStepped`), so with 20/20/60 TP1 (40% of the volume) retires L1 and L2 entirely and leaves only the deep leg with its break-even stop, which the X0 replay (closes at the volume-weighted entry, stop at L1 + 6 ticks) does not model; live Vc can therefore differ from +0.05 per trade in either direction.
- Docs: the confluence floor of supply/demand/order block/FVG reads only the zone score (documented as it is; PR-X0 branch C). `docs/strategies/candle-confirmation.md` "Known limits" is corrected (which strategies carry a zone score, as read at each call site and measured over 21 days), the four strategy docs and `docs/analysis-engine.md` say so, and a "Measured (PR-X0, 23 Nov)" section records touch-only n 10 (+0.27 R) against confirmed n 3 (+0.84 R), neither owner rule met, re-run due about 2 Jan 2027 (touch-only) and 6 May 2027 (confirmed). No code, config or behaviour change.

- **FX3: hardening of FX1/FX2 (Algo Bot + Analysis Engine tests; no trading decision changes) and a correction of earlier deploy notes.** (1) **Test**: the engine must hand `fvg`, `order_block` and `key_level` the instrument's `execution_stop_min_pips` and `execution_pip_size` (EURUSD, GBPUSD, USDJPY, GBPJPY, XAU), the guard that keeps FVG/Order Block v12 from silently becoming v11. (2) **Guard**: every instrument that declares `exposure.currency` must declare the same values, or the instrument fails to load with both ids and values (`EffectiveInstrumentError`); today's config (both FX packs at 2) is unchanged. (3) **Planner pip value**: a JPY-quoted pair's money estimates (the risk leg's loss, entry-leg fitting, the group risk amount) use `1000 / USDJPY mid` from `price:USDJPY:spot` (not older than 300 s, mid 50-400), the executor's rule, through `app/autotrade/units.py`; the configured `contract.pip_value_per_lot` stays the fallback and EURUSD, GBPUSD and XAU are returned exactly as configured. **Correction of the FX1, FX2 and KL12 entries below**: they say the owner must add keys to ansible `group_vars` and that `config-compiler` must pass them through. That is wrong: the repo's `config/` is the production configuration (Ansible ships it unchanged; values set only in ansible-library `group_vars` have no effect) and no `config-compiler` exists in this repository, so **no ansible change is needed** for any of them. The same stale instruction is removed from `docs/operations.md`, `docs/research-data.md` and the FVG, Order Block, Supply and Demand strategy docs. **Deploy**: Algo Bot only.

- **FX2 part 1: FVG v12 and Order Block v12 judge room against the risk execution actually takes (Analysis Engine).** Both strategies judged `no_target_room`, the `fallback_target_r` target and `room_r` against the STRUCTURAL risk, while execution widens a structural stop tighter than the instrument floor to the floor and places 1R/2R on the widened risk (32 of the 34 FX FVG/Order Block trades since 4 Nov, median 1.83x). A 5-pip structural stop with a 12-pip floor and an obstacle 9 pips away passed `minimum_target_r: 1.0` with 0.75R of real room. They now use `StopBudget.EffectiveRisk` (what Confluence Zone, iFVG and the SD-5 planner already use); `room_r_structural` is published next to `room_r`. Invalidation, entry band, stop-budget fit and obstacles are unchanged; gold (structural stop above its floor) is judged exactly as before.
  - **Measured before merge** (44 FVG/Order Block `algo_auto` trades closed 4-20 Nov, snapshot recompute `room_r x technical/final` against `minimum_target_r` 1.0): v12 would have refused 11 (FX only, XAU 0) with net R **-9.44** against +5.26 for the 33 kept, so the pre-registered rule ships it (an engine-exact recompute from the creation envelopes gives 9 refused, -7.44). No config key was added: nothing to hold back.
  - **Tests**: `room_test.go` in both packages (5-pip structural / 12-pip floor / 9-pip obstacle: v11 publishes, v12 refuses `no_target_room`; 13-pip structural unchanged; gold and a no-budget instrument byte-identical; fallback target = `fallback_target_r` x effective risk). **Deploy**: Analysis Engine only; `analysis.strategies.fvg.version` and `order_block.version` are `v12` in `config/analysis.yml` (repo config reaches the host unchanged, nothing to add in ansible `group_vars`); opportunity ids of both strategies change with the version. Rollback: revert the commit.

- **FX1 part C: stop-widening cap on the JPY pack; instrument-aware `kl_replay.py` (Algo Bot only; nothing else qualified).** The replay tool now takes the symbol's own ladder, stop cap and spread from config, replays every strategy (`--strategy '%'`) and applies the pre-registered rule (`--decide` pools the pairs into the two packs). Run read-only in production on the 198 FX trades closed since 4 Nov: fidelity gate PASS on both packs (USD majors 79/82 same sign, JPY crosses 113/115), **no exit or stop variant (V1, V3, V4) is eligible on either pack** (best: JPY V3 +0.06R per trade), V5 never implemented. **Stop widening ships on the JPY pack only**: widened >= 2x -0.281R (n 44) vs below 1.25x +0.307R (n 36); the USD majors fail (-0.494R below 1.25x). New optional `stop_envelope.max_floor_widening_ratio: 2.0` on USDJPY and GBPJPY, refusal `stop_floor_widening_exceeded`. One strategy x pair cell is listed and NOT applied: USDJPY Key Level (n 22, -0.43R).
  - **Tests**: `test_fx1_stop_widening.py` (refused past 2x with its measurements, allowed below, GBPJPY floor 22, a stop at the floor never refused, USD majors and XAU unaffected, invalid values refused); the replay's own `--selftest` covers every threshold of the rule. **Deploy**: Algo Bot only. Ansible `group_vars` (owner): add `max_floor_widening_ratio: 2.0` under `stop_envelope` of USDJPY and GBPJPY; `config-compiler` must pass the leaf through (it lands in `execution.reaction.stop_floor_widening_max_ratio`; absent means no cap). Rollback: remove the line.

- **FX1 part B: cross-pair currency exposure cap, shipped at 2 (Algo Bot only).** FX pairs share currencies, so three USD-long groups on EURUSD, GBPUSD and USDJPY are one USD bet that the one-group-per-pair rule did not see. New optional `exposure.currency: {max_groups_per_currency_direction: 2}` in both FX packs; a group counts on both currencies of its pair (BUY GBPJPY = long GBP, short JPY); refusal `currency_exposure_limit`; metric `currency_exposure_refused{currency,direction}`. Pending, submitted, partially filled and open groups count, also after TP1; the reservation is one Lua script across the pairs, unknown exposure fails closed, XAU is never touched.
  - **Pre-registered replay** (196 FX groups since 4 Nov, admission order, live windows): cap 2 refuses 16, refused net R -5.75 (mean -0.36R, halves -3.41 / -2.34), so the rule ships it **enabled**. Cap 1 (informational only) would refuse 127 at -21.61R. Limitation: a refused trade frees no later slot in the replay.
  - **Tests**: `test_fx1_currency_exposure.py` (third long-USD refused, BUY GBPJPY + BUY USDJPY count against short JPY, opposite USD sides allowed, TP1-booked group counts, unknown refuses, XAU unaffected, six concurrent candidates admit exactly 2) and the worker path in `test_tl_live2_worker_admission.py`. **Deploy**: Algo Bot only; the other FX pairs' executor snapshots must be fresh (production: 3-4 s old). Ansible `group_vars` (owner): add the `exposure.currency` block to `fx_usd_major_fixed_2r_v1` and `fx_jpy_cross_fixed_2r_v1`; `config-compiler` must pass it through. Rollback: remove the block.

- **Root card: the "Structure:" and "Order zone:" lines show for the zone family only (Algo Bot, display only).** Every strategy now publishes a `structure` block (Key Level since KL11, Trendline, Confluence Zone, Flip Zone, iFVG, Break & Retest, ...), which made those two lines appear on setups whose structure is a reaction band or a line rather than a zone to read. `structure_lines` now returns nothing unless the setup is Supply/Demand, Order Block or FVG (`STRUCTURE_LINE_STRATEGIES`, the set the function's own documentation named); nothing else on the card, no price, stop or volume changes. Tests: `tests/test_root_card_structure_lines.py`. **Deploy**: Algo Bot only. To show the lines for another strategy, add its catalog name to the set.

- **RUN-2: Impulse Pullback publishes again; Asia Range investigated and left unchanged (Analysis Engine, config only).** With RUN-1's refusal counters, a replay on 33 h of production XAU M1 bars showed Impulse Pullback's gates one at a time: the dealing-range side rule refused 1,739 evaluations, then each loosening moved the refusals to the next gate. Five leaves changed, each the next binding gate: `impulse_displacement_atr_multiple` 4.0 -> 3.0, `impulse_body_dominance` 0.5 -> 0.3, `pullback_corrective_ratio` 0.7 -> 0.85, and `auto_algo.strategies.scalping.location.pullback_buy_maximum_position` / `pullback_sell_minimum_position` 0.60 / 0.40 -> 0.70 / 0.30 (equal to the Algo Bot's `entry_location.trend_pullback` limit; the engine was stricter than the check that follows it). **Asia Range is not changed**: its 9 structures a week all end in real market outcomes (no reclaim, no retest), and loosening everything together still gave 0 candidates.
  - **Measured** (five symbols, production bars; master vs this change): Impulse Pullback 0 -> 1 candidate on 33 h (6 published in all of November with the old values); **3,737 events of every other strategy identical, 0 different**; the candidate validates, adapts in Algo Bot and is allowed by the execution policy with the quote inside its zone. Expect a candidate every day or two, not a stream; candidates are not trades and **no outcome or profitability claim is made**.
  - **Tests**: the shipped Impulse Pullback values. **Deploy**: Analysis Engine only (config); opportunity ids of Impulse Pullback change. Rollback: restore the five leaves.

- **RUN-1: CRT, Round Number and Shock Retest publish again; every quiet strategy now reports why it refuses (Analysis Engine).** Read-only production forensics found that enabled strategies published nothing for different reasons, and two could not even say why. (1) **Round Number**: `entry_band_pips` 15 -> 30; ZL-1's 30-pip XAU minimum entry zone refused every 15-pip band (33 a week). (2) **Shock Retest**: `shock_range_atr` 3.0 -> 2.0, `shock_leg_atr` 4.0 -> 3.0; it never saw a shock in three months. (3) **CRT**: `minimum_h1_range_atr` 1.5 -> 1.0 and a CRT-specific `confluence_floor: 1` (a strategy that declares its own floor now keeps it in `applyLegacyDetector`; every other strategy keeps the shared floor 2). (4) **Observability**: CRT now reports the refusal reasons `Analyze` already computed, and Impulse Pullback reports one reason per gate (`strategy_refused`); `replaycapture.Options.Telemetry` lets a replay read the engine's counters. Asia Range and Impulse Pullback are **not** changed: loosening their thresholds a lot still produced 0 candidates, so their blocking gates (Asia windows; the dealing-range side rule and the M5 impulse detector) need a design decision; the counters now show where they stop in production.
  - **Measured** (production bars, five symbols, about a week; replay of master vs this change): CRT 0 -> 18, Round Number 0 -> 18, Shock Retest 0 -> 2 candidates; **3,699 events of every other strategy are identical, 0 different**; all 38 new opportunities validate against `opportunity-v1`, adapt in Algo Bot and 36 pass the execution policy (2 Round Number are refused for ladder geometry). Candidates are not trades: of the zone strategies only about 3% become plans (exposure and barrier rules), and **no outcome or profitability claim is made**.
  - **Tests**: per-strategy confluence floor (CRT 1, others unchanged), Round Number band >= XAU minimum entry zone, CRT and Impulse Pullback refusal reporters. **Deploy**: Analysis Engine only; opportunity ids of the three strategies change. Rollback: restore the leaves.

- **Trendline M15 events are no longer refused as `event_too_old` (Algo Bot only; the age limit is now per timeframe).** Production, 11-18 Nov 2026: 22 of 23 M15 Trendline events were refused with `event_age_seconds` 901-909 against `max_event_age_seconds` 900. The engine stamps an observation with the OPEN time of its bar and publishes it when the bar CLOSES, so an event is at least one bar-length old on arrival (300 s for M5, 900 s for M15); the 900 s limit left an M5 event 600 s of grace and an M15 event none. `limits_for_timeframe` adds the extra bar length (M15 limit 1500 s; M5, M1 and unknown timeframes unchanged, so every other strategy is byte-identical; delivery lag and the engine's own expiry are untouched). Trendline is the only strategy observed on M15. The refusal reason lives in `analysis_shadow_decisions`, not in the log line. **Expect little more execution**: of the 28 M5 Trendline events that reached the trigger, 27 died at plan build on exposure and opposing-barrier rules (same-direction active before TP2, FX opposite, opposing entry contained, XAU opposite separation), which are owner rules and unchanged. Tests: `tests/test_event_age_by_timeframe.py` (a real production M15 envelope that was refused at 903 s is adapted; 1501 s is still refused; fails without the fix). **Deploy**: Algo Bot only. Rollback: revert.

- **KL12 revert: XAU Key Level is back on the default 1R-4R ladder (owner decision, 19 Nov 2026).** The `overrides.execution.targeting_by_strategy.key_level` block (close everything at 1R, no breakeven), live since the KL12 deploy, is removed from `config/instruments.yml`: new XAU Key Level plans again have four targets (1R/2R/3R/4R, 40/20/20/20) with breakeven after 1R, like every other XAU strategy. Plans already open keep the ladder they were built with. The strategy-scoped targeting mechanism stays (inert without a block, validated when one is configured), as do the replay script and the `tp1_full` journal label; the tests now prove the shipped default and exercise the mechanism through an injected override. **Deploy**: Algo Bot only. If the production configuration (ansible `group_vars`) was given the same block, remove it there too.

- **KL12: XAU Key Level closes everything at 1R (new `overrides.execution.targeting_by_strategy`; Algo Bot only).** Rule branch applied: the read-only replay of the 46 November XAU Key Level trades (`algo-bot/scripts/kl_replay.py`) passed the fidelity gate (V0 same sign on 36/46, |V0 - actual| 8.88R <= 11.5R) and **only V1, close everything at 1R with no breakeven, was eligible** (+0.360R per trade over the actual result, expectancy +0.087R, better in both halves); V2-V5 did not qualify (V5, entering the whole volume at one price, is forbidden by the 2026-11-06 owner rule and is not implemented). `config/instruments.yml` gives XAU a `targeting_by_strategy.key_level` block (`reward_risk 1.0`, `target_r_multiples [1.0]`, `close_ratios [1.0]`, `breakeven_after_r null`); the resolver (`EffectiveInstrument.targeting_for_strategy`, used by `_instrument_fixed_targeting` and `technique_fixed_rr_targeting`) validates the block when the instrument is built and matches the strategy by key. Every other XAU strategy, Key Level on FX, the scalp book, Manual /algo, entries, stops and the risk leg are unchanged. A completed one-target group is now journalled `tp1_full` instead of `tp1_stop`.
  - **Read this before trusting it.** The replay enters the whole position at the first fill, V0 is more optimistic than reality (-3.67R vs -12.55R actual), 22 of 46 trades are replayed on M15, and V1's own expectancy is +0.087R (+0.528R/trade better than actual on the M5 trades, +0.176R on M15). It also gives up the 2R-4R upside. Re-check at about 40 post-deploy trades with the OBS1 excursion columns.
  - **Tests**: `tests/test_kl12_strategy_targeting.py` (XAU Key Level resolves the 1R ladder under either name; every other XAU strategy, FX Key Level and the scalp book are unchanged; invalid blocks rejected at load; a full plan build gives one TP1 at 1R with no breakeven and the same entry/stop as before; `tp1_full`); the replay script's `--selftest` runs in CI. **Deploy**: Algo Bot only. The production configuration is composed outside this repo (ansible `group_vars` / config-compiler): the same `targeting_by_strategy.key_level` block must be added there for the override to be live. Rollback: delete the block.

- **OBS1: every `algo_auto` trade now records its MFE/MAE, and the scalp excursion finally moves (Algo Bot only; no trading behaviour change).** Two defects: (1) the excursion path in `stats_ingestion` returned early for anything outside the scalp bucket, so Key Level, Supply Demand, Confluence Zone and every other zone strategy never had an MFE/MAE; (2) `excursion_from_opportunity` set `max_high = min_low = entry` and nothing advanced them, so every stored scalp `mfe_pips`/`mae_pips` was 0. New `app/autotrade/excursion.py`: one Redis state per group (`autotrade:excursion:<group_id>`, TTL 7 days) opened by the group's first fill (later fills never move the reference), advanced by every closed M1 bar of the symbol (bid OHLC, no spread adjustment; the fill minute is excluded because the intrabar order is unknown), written to new nullable `auto_trade_results` columns `mfe_pips, mae_pips, mfe_r, mae_r, mfe_at, first_fill_at, excursion_bars, excursion_method ('m1_bar_v1')` at close and deleted when the group ends. A trade that closes inside its fill minute stores NULL, not 0. Scalp outcomes take their MFE/MAE from the same tracker. History is NULL (no backfill); `algo_manual` is not tracked.
  - **Safety.** The tracker never raises into the trading path (hooks catch, log and count `excursion_update_failed`); when nothing is open the worker pays one SMEMBERS per M1 bar. Counters: `excursion_started`, `excursion_finalized`, `excursion_missing_at_close`, `excursion_update_failed`.
  - **Verified** against a throwaway PostgreSQL 17: the migration is idempotent, a later close overwrites with the fuller extremes, a stateless re-delivery keeps what is stored. Tests: `tests/test_excursion_tracking.py` (BUY/SELL, fill minute excluded, second fill, scalp and non-scalp tracked, scalp MFE moves, failures never raise, missing state, state lifetime). Docs: `docs/research-data.md`. **Deploy**: Algo Bot only; the columns are added at start-up (`ADD COLUMN IF NOT EXISTS`). Rollback: revert (the columns stay, unused).

- **KL11: Key Level v11 withdraws a reaction once its band has been closed through (`structure_close_buffer_atr`, new leaf 0.0).** The full reaction band is now Key Level's published `structure` (M5, rounded outward to the price digits, no swing, no zone id) and the engine's structure-close rule covers it: the first M5 **close** beyond the band's far edge (BUY low / SELL high) by more than the buffer withdraws the opportunity with `STRUCTURE_CLOSED_THROUGH` (a wick that closes back inside never does; a withdrawn one never reopens; a later reaction is a new opportunity). Until v10 only a close beyond the stop or 24 h ended it. The engine's buffer is now per strategy (`strategyBreakBufferATR`): Order Block's `confirmed_break_buffer_atr` rule is unchanged and independent of Key Level's. The level's role (v9) and `expiry_hours` (24.0) are unchanged; Key Level is not a ZL-1 `ZoneReporter` (its structural id is the level's drifting price).
  - **Measured** (five production captures to 18 Nov): the same 1 702 opportunities with identical entry, stop, target, evidence and quality (only `structure` and the version-bearing id differ; other strategies' 1 751 events identical but `config_fingerprint`; all payloads valid `opportunity-v1`); 1 078 (63%) withdrawn at a median 6-13 M5 bars; **no first fill is prevented** (a close through the band is always preceded by touching it). Of 47 real November Key Level plans the captures cover, the band had been closed through before admission for 2 (FX, -0.51R) and for none of 25 XAU: **KL11 does not address the XAU Key Level loss (-12.55R over 46 trades in November)**; wait time did not separate outcomes either, so `expiry_hours` stays 24.0. No P&L claim.
  - **Tests**: Book (close vs wick, margin, M5 vs other frames, no reopen), Key Level candidate (full band, deep-entry cut, structure contains the normalised entry, expiry follows `expiry_hours`), engine (shipped config, malformed/missing leaf rejected, per-strategy buffers, price-unit buffer). **Deploy**: Analysis Engine only; opportunity ids change once. Rollback: revert.

- **SD-4 audit: supply/demand technical quality is measured on the right timeframe and counts each fact once (`supply|demand.quality.v4`).** Quality-only change: the same 380 opportunity IDs, entries, stops, targets, evidence and admission before and after (replay of five production captures; no payload field except `quality` differs; other strategies' 3 073 events byte-identical); `Quality.Overall` is still the mean of the ten `score_*`; ranking stays disabled; no gate, config, contract or strategy-version change. Six defects, each reproduced by a test that failed on v3: (1) `zone_precision` divided the M15/H1 structural width by the **M5** ATR (zero on 52% of published opportunities; H1 mean 0.03, now 0.91; the same zone scored 0.05 or 1.0 depending on the M5 ATR) - it now uses the structure frame's ATR; (2) a missing M5 ATR was fabricated as 1.0 - now no credit and `execution_atr_available` / `structure_atr_available` say so; (3) `structure_shift` ranked CHoCH over BOS without evidence - now 1 for either, kind published; (4) `swing_significance` (min(left, right) prominence) double-counted the departure - now the swing's approach (`MajorSwing.ApproachATR`, known from the first bar after the swing); (5) `rejection` scored the touch bar when no pattern was recognised - a touch-only trade stays eligible and scores 0 with `reaction_confirmed` 0; (6) `zone_freshness` could not tell fresh from once-retested - now `Fall(touches, 0, maximum_zone_touches + 1)`. The legacy zone keeps v2.
  - **Real data** (380 opportunities on 62 zones, five symbols): Overall 0.436 -> 0.485; precision zero 52% -> 0%; M15 / H1 Overall 0.474 / 0.369 -> 0.502 / 0.456; `entry_plan.room_r` equals `quality.effective_room_r` on all 380 (`room_reward_risk` is over the structural, pre-floor risk and differs on 149 when the stop floor widens the stop). Hypothetical per-zone outcomes (53 filled zones): Spearman(quality, R) -0.02 [-0.29, +0.26] - **quality is not shown to predict outcomes; ranking stays disabled; no profitability claim.**
  - **Not applied (separate behavioral change):** the confluence audit found session levels at one price summed by name (55 cases) and pool + session + key level overlaps; de-duplicating session levels by price would change the published set 380 -> 368 (14 lost, 2 gained, 5 of 60 zones). Recorded with its impact in `docs/strategies/supply-demand-structure.md` (SD-4 audit); thresholds, weights and gates are untouched.
  - **Deploy.** Analysis Engine only; additive float measurements in `quality.components`. Rollback: revert.

- **SD-3 audit: a zone is the base the departure LEFT, anchored on the swing that is its extreme, with strength fixed at formation (supply v14, demand v12).** Audit of the zone formation as merged in #886/#887; the defects below were reproduced by tests that failed on it and fixed; no config value changed. (1) Forward candles joined the base unconditionally (an unrelated 2.8-ATR rebound stretched the zone); (2) `base_max_candles` bounded only the backward extension; (3) the first swing in bar order claimed the departure and the base then took a higher extreme with it, so `AnchorPrice` was not the anchoring swing's price (**226 of 1 043 zones on production windows**); (4) a swing candle that is itself the departure's first impulsive candle belonged to the base with its whole range, swallowing the departure's travel; (5) `standing()` read the whole history length, so adding bars downgraded a formed zone to WEAK after 150 bars; (6) a slow rising staircase was absorbed into a "base"; (7) the zone depended on whether the departure's first candle's swing was confirmed yet. The base is now built from the departure backwards (contiguous, `base_max_candles` over the complete base, within `maximum_zone_atr`), the base's extreme must be a confirmed swing (else rejected with a reason, never guessed), one swing anchors one zone, strength is read as of the formation bar and is fixed, and age is a separate `Aged` state (`zone_aged`: not offered, no confluence).
  - **Real data** (production closed bars, 9-12 days, five symbols, M15/H1 bar by bar): 1 043 -> 918 unique zones, mis-anchored 226 -> 0, bases with an unrelated impulse 30 -> 0, regions published 104 -> 0, strength strong/moderate/weak 23/575/445 -> 28/756/134, median width 1.92 -> 1.52 ATR. Published through the engine: **410 -> 380 opportunities, 67 -> 62 zones** (XAU 42 -> 79 on 6 -> 10 zones); other strategies' 3 073 events byte-identical. Hypothetical outcomes unchanged within noise (+0.02R -> -0.03R per zone, CIs overlap zero, XAU 9 zones unreadable): **no performance claim**.
  - **Tests** (`structure/swingzone_audit_test.go`, `swingzone_test.go`, supply/demand `swing_zone_test.go`): the defects, prefix replay and identity, association cases, a 60-market property test of every invariant and of exact supply/demand mirror symmetry, the entry band never rewriting the structure. Details and XAU examples: `docs/strategies/supply-demand-structure.md` (SD-3 audit).
  - **Deploy.** Analysis Engine only; no contract or config change. Strategy versions change, so opportunity IDs change once (and `structure.formed_at` is now the open time of the departure's first candle). Rollback: revert, or `zone_model: legacy`.

- **SD-2 audit: the major-swing structure break is read against structure, and a zone's strength is fixed at formation (supply v13, demand v11).** Audit of `ClassifyMajor` as merged in #886; four defects reproduced by tests that failed on it and fixed, nothing else changed. (1) The shift reference was the most recent RAW opposite pivot, so a one-bar dip (under 1.5 ATR of prominence) near a top was "the structure" and closing below it promoted an external high to MAJOR; the reference is now the most recent opposite swing that is significant (intermediate prominence) and was not closed through before the swing formed. (2) A level already broken before the swing formed could be broken again; no longer. (3) One close through one level was the shift of every swing above it; a broken level is now credited once (the highest swing, the earliest when equal). (4) CHoCH/BOS compared with the previous raw fractal; now with the previous significant swing. (5) A zone formed as moderate was upgraded to strong when a shift appeared bars later; strength is now read from the bars up to the formation bar and is the same at every later bar. New in the swing: `ShiftLevel`, `ShiftLevelTime` (the structure it broke).
  - **Real data** (production closed bars, 9-12 days, all five symbols, M15 and H1 evaluated bar by bar): MAJOR when first seen falls 113 -> 85 (every demotion used a raw pivot under 1.5 ATR as its structure); within the 150-bar relevance horizon every class change is an upgrade (642 up, 0 down); downgrades only happen to swings older than the horizon, when the window start evicts their left side. The published set at the shipped `minimum_zone_strength: moderate` is **unchanged: 410 opportunities on the same 67 zones**; labels move (MAJOR/strong 39 -> 20, INTERMEDIATE/moderate 360 -> 384). A `strong` minimum would publish fewer. Other strategies' 3 073 events are byte-identical.
  - **Tests** (`structure/major_audit_test.go`, `swingzone_test.go`, supply/demand `swing_zone_test.go`, `engine/sd_config_test.go`): the four defects; prefix replay of every candle prefix; truncation can only remove evidence; zero/NaN ATR, a hole in the feed, flat prices, restart; price mirror of the corrected logic; M15/H1 evidence reaches M5 from the close of its confirmation bar; the relevance horizon must fit the structure frames' windows. Examples and the full funnel: `docs/strategies/supply-demand-structure.md` (SD-2 audit).
  - **Deploy.** Analysis Engine only (no contract change); strategy versions change, so opportunity IDs change once. Rollback: revert, or `zone_model: legacy`. No config value changed.

- **SD-1 to SD-5: supply and demand zones are anchored on major swings and the AE chooses the entry from candidate prices inside the zone (supply v12, demand v10). Fewer, more structural opportunities: 1 095 -> 410 on 9-12 days of production bars.** The Analysis Engine owns all of it; Algo Bot records and decides nothing. Full description, evidence and rollback: `docs/strategies/supply-demand-structure.md`.
  - **SD-1 defects reproduced and fixed** (tests failed on the old code, supply and the mirrored demand): invalidation tested against the clipped entry slice's far edge instead of the structural one; `maximum_zone_atr` judged after clipping; terminal/spent zones given to the frames below as higher-timeframe confluence; the 6-bar reclaim allowance read as "terminal" while its window was still open, so a retired zone could come back. A breach is now pending until its window closes (not retired, not offered), reclaimed or terminal, and the verdict only moves forward. A dead zone is retired up to six structure bars after its breach instead of at it (`InvalidateByStructureClose` still retires a published opportunity at once).
  - **SD-2/SD-3.** `structure.ClassifyMajor` (causal, ATR-normalised: prominence, departure, dominance, external/internal, BOS/CHoCH shift, relevance) classifies swings MAJOR / INTERMEDIATE / MINOR; `structure.FormSwingZones` forms the zone from the swing, the actual base (found from the candles, not "the previous three") and the departure, and calls it strong, moderate or weak. Only `minimum_zone_strength` (moderate) or better publishes; a weak zone is context. New leaves under `strategies.supply|demand`: `zone_model`, `minimum_zone_strength`, `swing_*`, `base_*`, `minimum_zone_atr`, `strong_departure_atr` (hypotheses started from the displacement baseline, not tuned).
  - **SD-4.** `supply|demand.quality.v3` for swing zones (v2 stays for the legacy zone): `zone_departure` is the swing's departure; new `swing_significance`, `displacement_efficiency`, `structure_shift`; class and strength are measurements. `Overall` is still the mean of `score_*`; ranking stays off; no new gate.
  - **SD-5.** `strategyutil.PlanEntry` evaluates proximal / body / midpoint / deep / stop-cap-fit / room-fit prices (not deeper than `entry_max_depth_fraction` 0.5) against the unmoved structural invalidation, the stop cap and floor, the room limited by the canonical opposing barrier and the instrument's minimum entry width (XAU 30 pips), and takes the shallowest feasible; nothing feasible is refused (`stop_beyond_cap`, `no_target_room`, `no_feasible_entry`). The effective risk (after the floor) now judges the room for these zones. New optional `entry_plan` and `structure.swing` blocks in `opportunity-v1`; Algo Bot copies six facts onto the match and the plan (never read by a decision). XAU 60/20/20 ladder, spacing, FX single entry, candle confirmation, ranking: unchanged.
  - **Evidence (hypothetical, not live).** Per zone, first fill, conservative simulator: previous master -0.24R [-0.44, -0.04] (109 zones); shipped model +0.02R [-0.27, +0.30] (53 zones). Not distinguishable from zero; XAU is 5 zones, all stopped out, unreadable. Median room of the published entries is 1.07R (at the minimum). 3 073 events of other strategies are byte-identical to master; every event validates against the schema and parses in Algo Bot.
  - **Deploy / rollback.** Deploy order: **Algo Bot first, then the analysis-engine**: the Algo Bot's contract models are strict (`extra="forbid"`), so an older Algo Bot refuses an event that carries the new `structure.swing` / `entry_plan` blocks (the same holds for the AMD `mad` fields of the previous change: they too need the newer Algo Bot first). cTrader needs no change. Opportunity IDs change once (strategy versions). Rollback with no redeploy: `zone_model: legacy` and/or `entry_model: proximal` in `config/analysis.yml`. Tests: Go (`structure`, `strategyutil`, `strategy/supply|demand`, `opportunity`, `engine`, `transport/kafka`), Python `tests.test_sd_zone_passthrough`.

- **AMD context v3: the Analysis Engine now reads the Asia range as dated, causal events (range sealed -> sweep -> reclaim -> expansion) and publishes each setup's relation to it; nothing trades, sizes or ranks differently.** AMD stays optional supporting evidence: no strategy imports it (a test fails if one does), selected V1 stars, `Quality.Overall`, admission, arbitration, ladders, stops and `quality_ranking: false` are unchanged, and a setup with no AMD (or a conflicting one) trades exactly as before. Replay of 11 days of production bars (XAU, EURUSD, GBPUSD, USDJPY, GBPJPY: 4528 opportunities) through the old and new engine: 0 differences in any published field outside the AMD block, 0 selected-star differences, 0 ordering/causality violations.
  - **Defects fixed in `internal/mad`.** (1) The Asia box used fixed UTC hours while the session domain follows daylight saving: in winter it ended an hour early and was left unsealed for that hour (sealed came from the session label). It now uses the session calendar window and is sealed by the first bar at or after the window close. (2) A bar beyond a still-forming Asia box counted as a sweep. (3) A sweep and its reclaim had to be the single last bar; a sweep one bar earlier fell back to "accum". (4) The primary timeframe's snapshot was stamped on every opportunity whatever timeframe observed it. (5) Nothing aged: yesterday's Asia range kept labelling setups until the next Asia open. (6) A history that began inside the window, a feed gap, or an H4/D1 bar produced a range anyway. (7) `Classify` used the config without the instrument pip size. (8) Accumulation affinity was 0 by accident (`StrategyScore` never assigned); it is now explicitly neutral.
  - **New optional `technical_context.mad` fields** (`opportunity-v1`, version 3): `timeframe`, `active`, `observed_at`, `range` (id, bounds, window, seal time, bars), `sequence` (id, status partial/complete/invalidated/stale, stages, dated sweep/reclaim/expansion with ATR-normalised measures, invalidation reason), `relation` (aligned/conflicting/partial/irrelevant/unavailable) with `relation_reasons` and `evidence_ids`. Relevant strategies: CRT, iFVG, Key Level, Trendline, Range Scalp (fade); every other strategy is `irrelevant` with no evidence (impulse scalps by design, `asia_range` because it owns the same range).
  - **Algo Bot** copies the new facts onto the match and the plan's `analysis` block (`mad_alignment`, `mad_alignment_reasons`, `mad_range_id`, `mad_sequence_id`, `mad_sequence_status`, `mad_timeframe`, `mad_active`), stored in the plan snapshot. It never reads them (a test fails if `execution_policy`/`execution_route` do); older events without them parse unchanged.
  - **Not proven.** Of the 91 executed trades matching a replayed opportunity only 30 belong to an AMD-relevant strategy and 21 of those had no AMD evidence: no outcome claim is made and ranking stays off (see `docs/amd-context.md`).
  - **Deploy.** Safe in any order and with no other change; Algo Bot only records. Config: `analysis.mad.sequence.validity_hours: 8` (new, required by the engine). Rollback: revert the PR (no data migration). Tests: Go (`mad`, `engine`, `replaycapture`), Python `tests.test_amd_context_passthrough`. Docs: `docs/amd-context.md`.

- **XAU ladder: one price per leg, one price unit apart, restored for Manual `/algo` and Auto Algo; risk leg unchanged.** ZL-1 had made the default layout spread the three legs from the near edge out to the zone's far edge (4300.00-4303.00 gave 4303.00 / 4301.50 / 4300.00, and a leg could land next to the risk leg, which the planner then dropped). `execution.xau_ladder.spread_across_zone` is now `false` (and the code default), so the ladder is the original one again: 60/20/20 over three prices **1.00 apart** from the near edge (the live quote inside the zone): 4303.00 / 4302.00 / 4301.00; two prices (60/40) when only that much depth is left. Every price is still distinct, 10 pips apart after rounding, and a zone that cannot hold two is still refused (`ladder_geometry_unavailable`). Manual and Auto share the builder, so both change. The risk leg is untouched (same price 15 pips inside the stop, same size, declared by the planner); with legs 1.00 apart from the near edge it no longer collides with an entry leg (the 40-pip XAU zone that dropped it under the spread layout keeps it). `spread_across_zone: true` brings the spread layout back. Spec cases in `contracts/autotrade/xau-ladder-spec.json` and `tests/test_zl1_ladder_and_zone_width.py` updated; no Go or C# change. Deploy: algo-bot only.

- **TL-LIVE-2: Trendline is traded at ONE price, the projected line (owner-approved exception), on M5 and M15.** Detection, two-anchor validation, the interaction band, the stop budget, target room and `require_candle_confirmation=false` are unchanged; the strategy is **v9** (opportunity ids change once at deploy).
  - **Analysis Engine.** `entry` stays the interaction corridor; the executable entry is the new typed `execution` block (`model: single_price`, `price`, `timeframe`, `projected_at`, `valid_until`, `proximity`, `slope_per_bar`; `opportunity.SinglePriceExecution`, `contracts/analysis/opportunity-v1.schema.json`): the line's value at the open of the next bar, from closed bars only, rounded to the tick, bounded to `single_price_validity_bars` (M5 6, M15 4) and to `single_price_max_drift_atr` (0.25 ATR) of line movement. The opportunity expires at `valid_until` (the strategy's 12 h no longer applies). No 30-pip zone is published; the XAU 30-pip minimum exempts exactly a candidate that declares the model from an approved strategy (`opportunity.SinglePriceStrategies` = Trendline, enforced by `Candidate.Validate`, not by name alone); Trendline is still not a scalp. Trendline also reports a verdict on its lines (ZL-1 mechanism): `TRENDLINE_BROKEN` / expired ends the opportunity and withdraws the order.
  - **Algo Bot.** `ExecutionBlock` parsed and validated; `StrategyMatch` carries the typed execution; one resting `single_limit` at the price (no L2/L3, no ladder, no risk leg, no card rounding, no widening), plan `expires_at = valid_until`, never chased (`entry_beyond_projected_line`), stale refused (`projection_stale`), market entry not used (a limit at the line is price-protected), exposure/overlap/room/stop envelope unchanged. `GO_EXPIRY_REASONS` unchanged; `TRENDLINE_BROKEN` invalidates.
  - **cTrader.** `entry.proximity` on `single_limit`: not submitted once the quote left the line by more than it; expiry withdraws a resting order; a restart does not revive it.
  - **Evidence.** Replay of 9 days of production closed bars (XAU, EURUSD, GBPUSD; M5, M15, H1) through this engine and Algo Bot: Trendline opportunities old (zone mode, with the 30-pip rule) XAU 3 / EURUSD 30 / GBPUSD 18, new XAU 19 / EURUSD 29 / GBPUSD 18; **66 of 66 new opportunities become one `single_limit` plan** (the 3 old XAU ones were 3-leg ladders with a risk leg). The real worker path (`_publish_trade_plan_v8`, in-memory Redis) publishes the XAU M5 BUY at 3900.64 and the EURUSD M15 SELL at 1.1197 as one order each, and refuses a quote already beyond the line. **Replay is not live execution**; about a third of the projections are valid for one bar (the median line moves 0.12 ATR per bar), so expect a low fill rate: the three leaves are the tuning surface.
  - **Deploy (in this order; each step is safe alone).** 1) algo-bot (understands `execution`; an older Algo Bot refuses an event carrying it). 2) ctrader-engine (reads `entry.proximity`; an older executor ignores it and places the same limit unguarded). 3) analysis-engine (publishes it). Then verify live: Trendline opportunities in `analysis_opportunities` carry `creation_envelope.payload.execution`; Algo Bot log shows `go_opportunity` plans with `entry.type single_limit`, `legs []`; Redis `execution:plan:<id>` has `order_price` at the projected line and `entry.expires_at` = `execution.valid_until`; `execution:plan_runtime:<id>` shows one order; expiry or a break produces `execution:plan_cancel:<id>` and the order is withdrawn. **Not verified live in this PR.** Rollback: `strategies.trendline.single_price_execution: false` (zone envelope again; the XAU 30-pip minimum then applies to Trendline).
  - Config: `analysis.yml` strategies.trendline (v9 and four `single_price_*` leaves). Tests: Go (`opportunity`, `trendline`, `engine`, `transport/kafka`, `replaycapture` real-data: projection, lifecycle with a control, switch off), Python (`test_tl_live2_single_price.py`, `test_tl_live2_worker_admission.py`; CI installs `fakeredis` and `lupa`), C# (`SinglePriceRuntimeTests`).

- **ZL-1: a stale zone can no longer leave an executable opportunity, a non-scalp XAU trade is never admitted with a fake or sub-30-pip entry zone, and the bot no longer plans or submits DCA legs at one executable price.**
  Three root causes, one PR (analysis-engine, algo-bot, ctrader-engine).
  1. *Zone lifecycle.* An opportunity's only terminal conditions were a close beyond its stop, a close through an order block's structure, and its 24 h deadline; a zone that was spent, invalidated or gone left its published opportunities live (the strategy simply stopped re-emitting them), so a pending ladder sat at the broker until the stop or the clock. Supply, demand, order block and FVG now report a verdict on every zone they read (`strategy.ZoneReporter`, `strategyutil.ZoneLedger`), candidates carry `ZoneID`, and the worker retires every live opportunity on a terminal zone (`Book.RetireByZones`, reasons `ZONE_INVALIDATED`, `ZONE_MITIGATED`, `STRUCTURE_CLOSED_THROUGH`, `ZONE_EXPIRED`) through the existing invalidation event; Algo Bot treats `ZONE_EXPIRED` like `SETUP_EXPIRED` (`GO_EXPIRY_REASONS`: setup EXPIRED, cancel intent source `opportunity_expired`). Remote or dormant zones are live and untouched; the retest touch that fills a ladder does not retire it (`maximum_zone_touches` stays an admission limit). Already filled legs are never closed (the cancel intent only withdraws unfilled legs; tested end to end). Telemetry `go_opportunity_zone_retired{reason}`. Not covered (own invalidation, no re-detected zone): key level, trendline, break and retest, CRT, iFVG, flip zone, confluence zone, round number, asia range, shock retest.
  2. *Entry zone.* `_execution_entry_zone` widened every thin XAU zone toward the stop to 30 pips (50 for Break & Retest) and moved the invalidation out by the same distance, and a stop-budget cut band could be 3 pips. The engine now refuses a non-scalping XAU opportunity whose published entry zone is under 30 pips (`instruments.yml` XAU `stop_envelope.min_entry_zone_width_pips: 30`, pip 0.1 so 3.00; `entry_zone_below_minimum_width` in `strategy_refused`), the stop-budget cut minimum is 30 (`deep_entry_minimum_width_pips`, was 3.0), and Algo Bot refuses the same zone again and **no longer widens anything** (zones over 50 pips are still trimmed to the 50 nearest the near edge). Scalps (`impulse_pullback`, `range_scalp`, `impulse_retrace`) and FX are unchanged. **Expect fewer XAU plans**: a real production XAU Trendline of 12.9 pips was a plan before and is refused now (`tests/test_trendline_timeframes.py`).
  3. *DCA ladder.* Legs were never checked against each other or the market: the ladder shrank its step to 0.20, started from zone edges the quote had already passed (a BUY leg above the ask is a marketable limit), the executor fired every undeclared `limit_ladder` leg at or through the quote as a MARKET order, and nothing compared a leg with the siblings already filled. `xau_ladder.price_ladder` now spreads the legs from the proximal edge (the live quote inside the zone) to the far edge (4300.00-4303.00: 4303.00 / 4301.50 / 4300.00) with every gap at least `execution.xau_ladder.min_leg_spacing_pips` (10) after rounding; where it cannot, the plan is refused `ladder_geometry_unavailable`; the plan declares `entry.min_leg_spacing`, Python and the executor validate it (duplicates, order, spacing, risk leg collision), and the planner drops a risk leg that would sit on an entry leg. The executor re-checks the quote before each leg, requires every ladder limit leg after L1 to rest at least `max(spread, tick)` off the market and the declared spacing from every owned sibling (real fill prices), and otherwise **skips** it (`skipped:limit_leg_marketable`, `skipped:leg_price_collides_with_sibling`, `leg_skipped` event, never resubmitted, never moved to another leg, a restart does not resubmit it; all legs skipped = `all_ladder_legs_skipped`). Gaps and slippage can still fill distinct limits near one price: these are the strongest feasible checks, not a guarantee. Manual `/algo` shares the builder and the spacing (a single typed price stays single).
  Config: `instruments.yml` (XAU `min_entry_zone_width_pips`, `deep_entry_minimum_width_pips`), `execution.yml` (`xau_ladder`). Deploy: analysis-engine, algo-bot and ctrader-engine together (an old executor ignores `entry.min_leg_spacing` and keeps the old leg behaviour; an old engine publishes thin zones that the new Algo Bot refuses). Rollback: `min_entry_zone_width_pips` removed and `deep_entry_minimum_width_pips: 3.0` restores the thin zones (Algo Bot no longer widens them), `xau_ladder.spread_across_zone: false` restores the one-unit step. Tests: Go (`opportunity`, `supply`, `strategy`, `engine`), Python (`tests/test_zl1_ladder_and_zone_width.py`), C# (`ctrader-engine/tests`, now run in CI).

- **Manual /algo entry card names the zone it trades; /trade_delete and /trade_modify no longer leave a card behind silently.** The card's `🏷 Setup:` line printed the strategy identity ("Supply Demand") for both sides; it now reads **Demand** for a BUY and **Supply** for a SELL (`strategy_names.side_zone_label`, the same helper the auto root card's `card_setup_label` uses; the strategy identity itself is unchanged everywhere else). Channel card deletion (`broadcast.delete_posts`) now tries both bot identities for every post (a forwarded Premium card or a card posted by the other bot must not stay for want of the right one), counts a message Telegram no longer has as deleted, logs Telegram's actual error, and returns the cards it could not delete: the `/trade_delete` ack lists them ("⚠️ N channel card(s) could not be deleted") instead of saying only "deleted", and `/trade_modify` DMs the owner when an old card stayed. I could not reproduce the reported "old entry card is not deleted" from the code or the production logs (no `could not delete post` warning was ever logged for a manual card), so this makes the failure visible with its Telegram error rather than claiming a root cause. Tests: `algo-bot/tests/test_manual_card_label_and_delete.py`; the test package now sets dummy bot tokens so the bot module imports in CI.
- **RN-1: Round Number validation, and quality model v3 (`round_number.quality.v3`; no trade, id, evidence or admission change).** The strategy was audited against its source and 11 days of production XAU M5 (`docs/strategies/round_number.md`, "RN-1 validation"): setup A (sweep/reclaim) never clears the confluence floor (0 of 28), setup B (break/retest) is all of what is published (13 of 13, all plain touches since `analysis.require_candle_confirmation` is `false`), the stop executes as the 50-pip floor for 12 of 13, and the same detector on levels shifted off the round numbers finds as many setups (B 22-36 per grid against 31, A 11-16 against 14); outcome differences against matched levels (+0.37R, CI [-0.20, +0.90]) and against existing strategies' round-aligned entries are inconclusive on 13 setups and 2 executed trades. Recommendation: keep as is and measure forward. One demonstrated defect fixed: `structure` read any change of character of the last bars, which for a stop run is the structure-shift candle itself in 10 of the 11 setups that have one (already credited by `force`); v3 counts only a change of character of the setup's own sequence (`choch_in_sequence` is published). The 13 published setups keep their score; 11 of 65 of the unfiltered population move (ten stop runs -0.08 to -0.09, one break +0.09). New: acceptance tests (`roundnumber/detect_test.go`, `engine/roundnumber_stop_test.go`: BUY/SELL sweep and break by reflection, failed reclaim, false breakout, missing and weak structure, minimum target distance, barrier ahead and on the wrong side, stop envelope, no future candle, determinism, same-event independence) and the read-only tool `analysis-engine/cmd/rnstudy`. Not changed, for the owner: `minimum_target_r` tests the structural stop (3 of 37 setups at the 1-star floor execute below 1R), `quality_ranking` stays `false`. Rollback: revert the PR.
- **Pine v2.21: fix `RE10110` ("the script takes too long to execute", 0.5 s) on AV PA v2.20, XAUUSD M15 (not measured in TradingView, which is the only compiler).** The v2.20 volume profile recomputed the whole period's intrabars on the last bar (a day on a 15m chart: up to 1,380 one-minute intrabars) and thinned a profile above 3,000 intrabars with 1,500 `array.remove` calls. v2.21: coarser automatic intrabar timeframes (15m chart 3m, 30m 5m, 1h-2h 15m, 3h-4h 60m), a profile is capped at 800 intrabars by pairwise merge and `array.pop` (no `array.remove`). Same periods, rows, POC and value-area rules; display only. If the error persists: `Volume profile` Off, then TradingView's Profiler. Rollback: revert the PR.
- **SQ-2: quality geometry measures the actual entry, effective risk and structural room (quality only; no trade changes).** Shared geometry in `internal/quality/geometry.go` and `strategyutil/quality_geometry.go` replaces `LocationScore` and `GeometryRoom`, which took `abs` of every distance: (1) `entry_location` is trade-aware, `chase = max(0, price - proximal edge)` for a BUY and `max(0, edge - price)` for a SELL, `Fall(chase / ATR; 0.25, 1.5)`, so a deeper fill is no longer penalised as a chase (publishes `entry_chase_atr`, `entry_favourable_depth_atr`); (2) the room is scored against the effective risk, `max(structural stop, the instrument's existing StopBudget floor)`, not the structural stop (a 6-pip structure under a 15-pip floor with 30 pips of room is 2R, not 5R; publishes `structural_risk_pips`, `effective_risk_pips`, `effective_room_r`); (3) a target behind the entry is no reward, a fixed reward:risk or a projection (Shock Retest's 1.272 extension, a measured move, a round handle) is not structural room unless a barrier is actually ahead, and the room is limited by the nearest valid opposing barrier of the canonical zone book with its buffer applied once (publishes `room_structural`, `target_room_pips`, `available_room_pips`, `barrier_ahead`, `room_limited_by_barrier`, `barrier_room_pips`). New quality model versions: `supply`, `demand`, `order_block`, `fvg`, `flip_zone`, `trendline`, `break_retest`, `confluence_zone`, `round_number`, `asia_range`, `shock_retest` v1 to v2, `impulse_pullback` v2 to v3; `key_level`, `ifvg`, `crt` (already trade-aware, v2) keep their scores and only publish the risk geometry. The engine injects the barrier policy (`barrier_buffer_atr`, `barrier_max_width_*`) into the eleven strategies; strategy config versions do not change. **Replay on XAU, EURUSD, GBPUSD, USDJPY and GBPJPY: 5,294 envelopes, entries, invalidations, targets, stop envelopes, evidence, identity and publication identical to before; `score_entry_location` up for 1,428 and down for none, `score_room` down for 3,216 and up for none.** Quality is stricter than the Algo Bot's execution room check where an entry sits inside an opposing wall (execution exempts a same-wall overlap for technique strategies): the trade is unchanged, its room score is 0 (`docs/strategies/quality-geometry.md`). `quality_ranking` stays false. Not deployed; no profitability claim. Tests: `internal/quality/geometry_test.go`, `internal/strategyutil/quality_geometry_test.go`, `quality_test.go` in the strategies, `internal/replaycapture/quality_geometry_test.go`, `internal/engine/scalproom_test.go`.
- **SQ-1: scalp room and quality are measured, not assumed (`range_scalp` v2, `impulse_retrace` v2, `impulse_pullback` v5).** Range Scalp and Impulse Retrace passed `math.Inf(1)` as the room of `ScalpTarget`, so the 2R price was always offered; now the room is finite and measured from the worst planned entry as the nearer of the strategy's own objective (Range Scalp: the far edge of the range; Impulse Retrace: the equal-leg projection `room_projection: 1.0` of the impulse beyond its extreme, because the extreme alone can never offer 1R from a retrace entry with the stop beyond the origin) and the nearest valid opposing barrier of the engine's canonical zone book (`internal/barrier`, side-correct, live, existing at the decision, the candidate's own structure excluded, the instrument's `barrier_buffer_atr` (XAU 0.15) applied once). A ladder rung that does not fit is not offered; with none the setup is refused (`no_opposing_room`, `no_ladder_target_fits_room`, plus the existing `stop_over_cap`; counted in `strategy_refused`). Quality: Range Scalp now scores `range_integrity`, `edge_probe` (bounded: a breakout-sized excursion scores 0), `entry_location`, `room_reward_risk` and `structural_support` (1 with a supporting wall, else 0: a fixed five-dimension schema on every opportunity; was `sideways` and the unbounded raw probe depth); Impulse Retrace scores `impulse_strength`, `impulse_efficiency`, `retrace_depth`, `invalidation_quality` and `room_reward_risk` (was `impulse_strength` only), where the room is scored as structural only when an actual opposing barrier is ahead (a room resting on the equal-leg projection alone stays eligible but scores 0 and is published as `projected_room_pips` against `structural_room_pips`); Impulse Pullback's corridor room is measured from the worst planned entry, not the context price, and its `room` dimension reads the corridor, not the selected rung. The overall stays the mean of the `score_*` dimensions; `quality_ranking` stays false. Unchanged: the 40-pip stop cap, structural stops, entry ladders, risk sizing, every non-scalp strategy (replay envelopes byte-identical on five symbols), the candle-confirmation switch. Config: `range_scalp` v2, `impulse_retrace` v2 (`room_projection`), `impulse_pullback` v5; the engine injects `barrier_buffer_atr`, `barrier_max_width_atr`, `barrier_max_width_pips` into the two room-measuring scalps. **Replay, XAU 2-9 Nov 2026: Range Scalp 26 to 24 (two refused for no room; of the 24, two limited from 2R to 1R, one by its range edge and one by a barrier); Impulse Retrace refused by the stop cap throughout. Deploy needs config versions v2/v2/v5 and the analysis-engine restart. Not deployed; no profitability claim.** CI (`autotrade-integrity.yml`, owner request) now also runs `go test ./...` and `python -m unittest discover -s tests -t .`. Docs `docs/strategies/range_scalp.md`, `impulse_retrace.md`, `impulse_pullback.md`; tests `internal/strategyutil/scalp_room_test.go`, `internal/strategy/{rangescalp,impulseretrace,impulsepullback}`, `internal/engine/scalproom_test.go`, `algo-bot/tests/test_scalp_room_quality.py`.
- **AE-CF1: candle confirmation is an execution condition (`analysis.require_candle_confirmation`, committed `false`).** One leaf in `config/analysis.yml` for all strategies (`docs/strategies/candle-confirmation.md`). `true` keeps every confirmation rule exactly as before (replays on XAU, EURUSD, GBPUSD, USDJPY, GBPJPY are byte-identical to the previous release); `false` lets a structurally valid setup execute when price reaches its entry location without an additional confirming candle, still evaluating and publishing the confirmation evidence whenever a candle shows it and never making one up (a touch-only setup carries no `technical_context.confirmation`, no `*_rejection_confirmed` / `*_retest_rejection` evidence and the evidence code `candle_confirmation_optional`). Converted: supply, demand, order_block, fvg, key_level, flip_zone, trendline, confluence_zone, ifvg, break_retest, round_number and asia_range (accepted-break kind), shock_retest, impulse_pullback (M1). CRT, the sweep/reclaim kinds, range_scalp and impulse_retrace have no separate confirmation candle: their sweep, reclaim, structure shift and probe close are the setup. Algo Bot: `go_opportunity_policy` stops requiring a reaction only when the option is off and Go marked the match `candle_confirmation_optional`; resting observations stay non-executable. Structure, invalidation, stop, target, room, the confluence floor, quality (`quality_ranking: false`) and all execution protections are unchanged. **Effect on live flow: with `false` the replay publishes materially more setups (supply 291 to 891, demand 316 to 847, fvg 136 to 793, order_block 117 to 308, key_level 1241 to 1447, confluence_zone 469 to 756); set the leaf to `true` to revert, no code change.** Not deployed or verified live. Tests added at owner request: `internal/reaction`, `internal/strategyutil`, `internal/engine`, `internal/replaycapture/candle_confirmation_test.go`, `algo-bot/tests/test_candle_confirmation_optional.py`.
- **TL-MTF1: Trendline v8 trades M5 and M15, and trades the second anchor's own reaction.** Trendline was blind to M15 (`RequiredTimeframes` was M5, the evaluation read `market.M5`) and, after v7, still required a further visit to the line: the reaction window started after the close that confirms the second anchor (`AnchorBConfirmedIndex + 1`), so a reaction at the second anchor itself (the bars from B to its confirming close) could never trade. v8: (1) `setup_timeframes: [M5, M15]`; each frame is evaluated against its own closed candles, swings, ATR, lines, regime and pools, and an M5 setup never needs M15 (or the reverse); the registry gets an optional `ClosedFrameEvaluator` contract (`EvaluateClosed(ctx, closed)`), so only the frame that closed is evaluated and a cold frame never holds another back (every other strategy is untouched); (2) the reaction window starts at the second anchor (`ReactionFrom(..., AnchorBIndex)`): option A of two researched, the line is published at the close that confirms B when the reaction at B is still inside the 3-bar window and the entry has not run, nothing is backdated and no further visit is needed (the alternative, a provisional second anchor qualified by a reversal candle, moves its anchor and was not built); (3) identity `trendline:<timeframe>:<kind>:<A time>:<B time>`, `StructureTimeframe` set (M5 and M15), evidence `m5_/m15_trendline_*`, M15 withdrawn by M15 closes; (4) per-timeframe parameters under `strategies.trendline.timeframes.<TF>`, with the geometry measured rather than copied: anchor spacing and slope in ATR per bar are the same on M5 and M15 (median 8 and 9 bars, 0.129 and 0.120 ATR per bar), so bar-count geometry stays in bars; (5) Algo Bot: the Trendline scope accepts `M5` and `M15` (and `m15_trendline_` evidence); nothing else of its policy changes. `trendline.quality.v1` unchanged (new measurements `timeframe_minutes`, `confirmation_age_bars`, `reaction_at_second_anchor`). Replay on 7 days of production captures, 5 symbols: published M5 26 to 35 (second-touch reactions, none lost), M15 0 to 4; refusal funnel per stage in `docs/strategies/trendline.md`; the 2,686 other-strategy envelopes are identical; 39 of 39 accepted by the adapter and build TradePlans; truncated-history replay identical (22 of 22). Tests (added at the owner's request; CI unchanged and does not run them): Go `strategy` (dispatch), `strategy/trendline` (config, eligibility, identity), `replaycapture` (M5/M15 BUY/SELL on a real EURUSD window, no lookahead, stale evidence, target room, independence, restart identity); Python `python -m unittest tests.test_trendline_timeframes`. **Deploy:** strategy version v8 needs `strategies.trendline.version: v8`, `setup_timeframes` and `timeframes` in the host `config/analysis.yml` (ships with the release); Go and Algo Bot ship together (an old Algo Bot refuses M15 with `confirmation_timeframe_unreviewed`).
- **SCALP-R40: 40 pips is the maximum planned stop of the M1 scalp lane.** `auto_algo.strategies.scalping.stop.maximum_pips` 70 to 40 (minimum stays 30) for `impulse_pullback`, `range_scalp` and `impulse_retrace`: a hard eligibility limit on the planned stop, from every planned executable leg to the absolute SL at broker precision, not a target distance and not a risk percentage. Go: the three detectors already refuse a wider structure and never compress it (`ScalpStopPips`, now with a 1e-9 pip tolerance for floating-point noise only), and the stop envelope on their opportunities is the dedicated 30-40 `scalp_stop_envelope` (not the XAU 50-70). Algo Bot: the Python fallback defaults are 40 (they were 70); the cap is enforced whatever envelope arrives (an old-cap envelope or none cannot lift it), checked again on the rounded absolute SL (`go_invalidation_over_max_after_rounding`) and on every planned leg (`scalp_stop_exceeds_hard_cap`), and a scalp plan's `entry.max_slippage_ticks` is the headroom under the cap (the generic 10, or 100 for a chase, could add up to 10 pips to a 40-pip stop; the executor's existing slippage check now doubles as the cap's pre-submission revalidation). Nothing else changes: R:R ladder, volume and the 0.5% setting, lifecycle, spread rules, ladders, Tricky Leg and every other strategy. Replay of 11 days of XAU: 62 scalp opportunities under the old cap (median stop 44 pips, 36 above 40), 26 under the new one (30 to 37.7 pips, all 30-40 envelopes); the 62 old-cap envelopes through the new Algo Bot plan 29 and refuse 33 with their measured distance (42 to 63 pips). Tests added at the owner's request (`go test` in four packages; `python -m unittest tests.test_scalp_stop_cap` in `algo-bot`); CI is unchanged and does not run them. **Deploy:** the config change and both services ship together; a stop order can still fill beyond its price in a market gap, so this is a cap on the planned stop, not a guaranteed maximum loss.
- **TL-1: Trendline v7, two anchors are enough.** Trendline published 95 opportunities in six weeks (6 in November) and none became a plan. Cause, in order: (1) the builder forced `max(1, minimum_validation_touches)`, so a line with exactly its two anchors was `tentative` and the strategy rejected tentative lines, and production required 1 validation (2 in chop), i.e. a third and, in chop, a fourth touch before a line could trade; (2) the latest closed bar itself had to touch the band and close on the valid side, so a reaction confirmed by the next candle was never published; (3) the thesis id was built from window-relative swing ids that change every bar, so one reaction was published as a new opportunity up to three times (15 of 41 setups in the replay were repeats once a reaction could be seen on more than one bar); (4) of the 9 most recent published, none reached a plan: the Algo Bot refused them at its own risk rules (opposing barrier x3, same-direction active before TP2 x2, FX opposite position, price at the stop, two expired unfilled), which are unchanged. v7: `minimum_validation_touches` and `chop_minimum_validation_touches` are 0 (`analysis.trendlines.minimum_validation_touches` too) and the builder allows zero; the reaction is a touch and a confirming candle inside `reaction_lookback_bars`, and the touch bar is judged for a real touch of the projected line from the intended side; the thesis id is `trendline:<kind>:<anchor A time>:<anchor B time>`. A line is still refused when broken, degraded, exhausted or stale, in chop without higher-timeframe alignment, with no structural target or an entry that ran, and every Algo Bot risk and exposure rule is untouched; the second anchor is never traded (the line is knowable only from the close that confirmed it). Replay on 7 days of production M5 (5 symbols): published 7 to 26 (one per reaction), 26/26 accepted by the adapter and static admission, 2,722 other-strategy envelopes identical, truncated-history replay identical. Not changed: the minimum span between the anchors (`minimum_span_bars` 20; dropping it to the spacing minimum would add 116 reactions from lines whose anchors are 3 to 18 bars apart, which is noise, not a second touch), target rule, stale rule, dedupe, `trendline.quality.v1` (see `docs/strategies/trendline.md`). **Deploy:** strategy version v7 requires `strategies.trendline.version: v7` in the host `config/analysis.yml` (shipped with the release).
- **Q-CRT1: CRT quality model v2 (`crt.quality.v2`).** Three of the eight CRT quality dimensions did not measure what the strategy confirmed or what execution takes; the technical contract (v3: H1 anchor, sweep, reclaim, structure shift, entry, stop, target, envelope, refusals) and the strategy version are unchanged, so opportunity ids, entries, stops and targets do not move. `room` scored reward over the structural stop although execution widens it to the instrument floor (CRT's stop is 4-12 pips against floors of 12-22; the floor binds in 64 of 76 setups, 11 execute below 1R, and the real GBPUSD SELL of 5 Nov scored room 1.00 at 5.11R structural and executes at 1.68R: 0.34); `structure` credited any CHoCH of the last bars, which in 41 of the 50 setups that had one was the structure-shift candle itself, already credited by `structure_shift` (v2 credits only a break from the sweep candle up to, not including, the confirming candle: 14 of 76); `range_position` was exactly 1.00 for every setup with the production `reclaim_retest` entry (the band is centred on the swept edge, so the position is a consequence of the entry rule) and is now scored only with `mss_retest` and published as `entry_range_position` otherwise, which was also wrong for a SELL (1.01-1.07, now 0.01-0.07); `entry_location` is now one-sided like Key Level and iFVG (latent under the production entry: no score changes). Five dimensions are bit-identical to v1. The engine now also injects `execution_stop_min_pips` into CRT's parameters (read by the quality score only; the detector, its cap and its refusals are untouched). New measurements: `room_r_effective`, `entry_chase_atr`, `choch_in_sequence`. Replay on 8 days of production M5 (5 symbols): 4 setups satisfy the production gates (EURUSD 1, GBPUSD 2, USDJPY 1; none published at the confluence floor in replay, see `docs/strategies/crt.md`) and 76 under widened gates, used only to measure the score's spread; mean Overall v1 to v2 0.74 to 0.57 (production-gate) and 0.68 to 0.55 (widened); same-symbol rank order flips in 140 of 545 pairs; Spearman between Overall and executed reward:risk 0.34 to 0.63; truncated-history replay gives identical scores (126 of 126); mirrored prices give identical scores for 68 of 76 setups, the other 8 differ only through the shared `techniquezone.MarketStructure` precedence (not changed). Historical replay, not live performance; no outcome-predictive claim (3 CRT v3 opportunities have ever been published in production, no plan snapshot to join). `Overall` stays informational (`quality_ranking: false`). **Deploy:** nothing to configure (no key, version or id changes); `quality_model_version` of new CRT opportunities is 2. Rollback: revert the PR.
- **Q-iFVG1: iFVG quality model v2 (`ifvg.quality.v2`).** Five of the nine iFVG quality dimensions did not measure what the strategy confirmed or what execution takes; the technical contract (v3: gap, inversion, retest, rejection, stop, target, entry, refusals) is unchanged and so is the strategy version. `room` scored reward over the structural stop although execution widens it to the instrument floor (iFVG's stop is 4-12 pips against floors of 12-22, so every FX setup is widened; a 6.6R GBPJPY SELL executes at 1.26R and scored 1.00); `retest_rejection` credited only wick and close although the detector accepts a body-led rejection (56 of 96 setups, capped at 0.56); `inversion_strength` ignored the body share and close location the detector requires, and its exhaustion limit did not bound the penetration; `entry_location` penalised price back inside the entry band; `structure` credited a CHoCH from the last N bars (a break before the gap or on the inversion candle itself) rather than one belonging to the setup. v2 fixes each (see `docs/strategies/ifvg.md`). The engine now also injects `execution_stop_min_pips` and `execution_pip_size` into iFVG's parameters (read by the quality score only; the detector, its cap and its refusals are untouched). New measurements: `room_r_effective`, `rejection_body_ratio`. Replay on 7 days of production M5 (96 geometry-valid setups, 55 published): the 2,605 non-iFVG envelopes and every non-quality field of the 55 iFVG envelopes are identical; mean Overall v1 to v2 XAU 0.72 to 0.72, EURUSD 0.71 to 0.70, GBPUSD 0.72 to 0.68, USDJPY 0.71 to 0.66, GBPJPY 0.67 to 0.62; truncated-history replay gives identical scores (28 of 28). Historical replay, not live performance; no outcome-predictive claim (no iFVG plan snapshot exists to join the 27 executed trades). `Overall` stays informational (`quality_ranking: false`).
- **Q-KL1: Key Level quality model v2 (`key_level.quality.v2`).** Three of the seven Key Level quality dimensions measured something other than the executable trade: `room` scored reward over the *structural* stop although execution widens a tighter stop to the instrument floor (84-98 percent of FX candidates; a 3.08R-to-structure GBPUSD BUY that executes at 1.03R scored 1.00), `entry_location` penalised price that had come back into the entry band as if it were late (550 of 907 replayed candidates), and `structure` credited a change of character that broke before the touch or after the confirmation (41 of 948). v2 scores `room` against the effective risk, `entry_location` only for price that ran away from the proximal edge, and `structure` only for a change of character from the touch to the confirmation bar. Entry, stop, target, ladder, evidence, admission and the strategy version (v10, so no config version change) are unchanged; `level_significance`, `htf_level`, `level_integrity` and `rejection` and every other strategy are byte-identical (replay: 1,048 other-strategy envelopes identical; all 948 Key Level candidates identical apart from `quality`). `Overall` stays informational (`quality_ranking: false`). Replayed mean Overall by symbol, v1 to v2: XAU 0.66 to 0.66, EURUSD 0.67 to 0.65, GBPUSD 0.66 to 0.63, USDJPY 0.68 to 0.65, GBPJPY 0.71 to 0.68; 2.5 to 13.7 percent of same-symbol pairs change order. Historical replay, not live performance, and no predictive claim. See `docs/strategies/key_level.md`.
- **T1.3: Key Level reaction confirmation (v10).** Key Level now owns its reaction confirmation (`keylevel/confirm.go`, the way supply, demand, order block and FVG do); the shared `reaction.Evaluate` and every other strategy are untouched. Patterns, priority, windows and thresholds are unchanged (a control run with the corrections off reproduces v9 exactly); three requirements make the confirmation belong to this level and reaction. (1) **The level must exist before it is reacted to:** touch and confirmation bars are at or after the bar on which the level became known (the confirmation bar of the swing completing its minimum count); 44 of 1,619 replayed reaction events (3%) were on the bar that itself completed the level. (2) **`rejection_choch` needs a CHoCH from the touch bar to the confirmation bar:** 55 of 70 such events (79%) had none (27 broke before the touch, 28 after the confirmation bar, so a candle was relabelled by evidence it did not have and its stars were credited the CHoCH); they now carry the pattern the bar shows. (3) **A rejection happens at the level:** 38 of 305 wick rejections (12%) were a hammer whose rejecting wick never reached the band, formed after an earlier touch, and 10 of 288 engulfings (3%) involved no candle at the band; both need the confirmation bar (engulfing: or the engulfed bar) to reach the band. `strong_reclaim` is kept and documented as a reclaim of the band's far edge (the comment said "near edge"; the code never did that and the comment in `reaction.go` is corrected). Replay of the last 5-7 days on all five instruments (identical closed bars, production config): confirmed reaction events 1,619 -> 1,494; published candidates 993 -> 948 (XAU 143 -> 143, EURUSD 81 -> 82, GBPUSD 364 -> 344, USDJPY 342 -> 324, GBPJPY 63 -> 55); 50 removed (18 formation bar, 14 wick away from the band, 9 rejection_choch whose relabelled pattern falls below the confluence floor, 2 engulfing away, 10 displaced by another level since one candidate is kept per bar; some overlap), 10 relabelled, 5 added by displacement; patterns on published candidates: sweep_reclaim 377 -> 381, rejection_choch 25 -> 5, strong_reclaim 331 -> 334, wick_rejection 133 -> 115, engulfing 127 -> 113; entry band, invalidation and target of every matched candidate unchanged; repeat opportunities for one already-confirmed touch 2 -> 0. Confirmations published one or two bars after their confirmation bar (29% of candidates: entry validity is checked at publication inside the three-bar window) are the lookback and are unchanged. Replay on truncated data reproduces every earlier decision, pattern and touch/confirmation time exactly (XAU, GBPUSD, GBPJPY, USDJPY); every other strategy is byte-identical; XAU and EURUSD carry the sweep evidence on every candidate; all candidates are admitted by the real Algo Bot adapter, admission and execution policy (Go-origin confirmation is not re-run in Python). **Active behaviour change:** about 4.5% fewer Key Level candidates (stars of a relabelled rejection_choch no longer include a CHoCH); no entry, stop, target, sizing, exposure or GBPJPY configuration change (GBPJPY keeps its v9 policy and publishes 55 instead of 63 in the replay window). `key_level` is v10, so opportunity ids change once at deploy. No profitability claim. **Deploy prerequisite:** `analysis.strategies.key_level.version: v10` in the loaded configuration (the repository config is deployed with the release; verify the host file, because the registry rejects a candidate whose version differs from the configured one). Rollback: revert the PR (v9); ids change back once.
- **T1.2: Key Level reads the role from market structure (v9).** `keylevel.Role` classified a level by substring-matching its kind label ("support", "resist", "high", "low"), but the level primitive only produces `reaction` and `round`, so every level was ambiguous (1,474 of 1,474 published opportunities since 1 Nov carried `m5_key_level_role_ambiguous`), the direction came from which side of the level price stood on, and `require_explicit_role` could never be satisfied (GBPJPY published nothing). New `keylevel.StructuralRole`: **support** = at least `minimum_touches` swing lows confirmed at the decision bar inside the level's band and no swing high; **resistance** = the mirror; **ambiguous** = mixed or too few swings (never resolved by where price stands); a role breaks only on `breakout_accept_bars` closed-bar closes beyond the band on the side it defends (`broken_support` below, `broken_resistance` above; a wick, a sweep or a single close accepts nothing; closes on the other side are price moving away); an ambiguous level price has accepted beyond is skipped as before; a broken role is never flipped (Break & Retest owns that). Support trades BUY only and resistance SELL only; ambiguous levels keep the old fallback where `require_explicit_role` is off. Replay of the last 5-7 days on all five instruments (identical closed bars): 49,838 level evaluations went from 0 support / 0 resistance / 6,588 ambiguous / 43,250 broken-skipped to 10,214 support / 9,237 resistance / 25,072 ambiguous / 5,315 broken; published candidates 1,142 -> 930 on XAU, EURUSD, GBPUSD, USDJPY: 302 removed were a BUY at a level made only of swing highs (149) or a SELL at one made only of swing lows (153), 14 were displaced by another level (one candidate is kept per bar), 104 were added (84 explicit-role levels the old code skipped or that displaced another level, 20 ambiguous levels that became the best level once a contradicted one left); no candidate changed direction on the same level and bar; **GBPJPY 0 -> 63 candidates** in 7 days (32 distinct level/direction theses, 34 support BUY, 29 resistance SELL, all with the invalidation beyond the band, structural stops 7-26 pips widened to the 22-pip floor). Replay on truncated data reproduces every earlier decision exactly (no look-ahead); every other strategy is byte-identical; all candidates are admitted by the real Algo Bot adapter, admission and execution policy. The reaction confirmation, invalidation, entry band, target, stop budget, sweep overrides, `StructuralID`, quality model and `keylevel.Role` (still used by Flip Zone and Impulse Pullback) are unchanged. **Active behaviour change:** Key Level candidates drop about 19% on the four existing instruments and GBPJPY starts publishing (at the historical FX publish-to-execute rate of about 2%, an expected 1-3 GBPJPY trades a week, with the same sizing, 22-35 pip stop envelope and 2% risk as the other FX pairs); `key_level` is v9, so opportunity ids change once at deploy. No profitability claim is made. **Operator note (hard prerequisite):** set `analysis.strategies.key_level.version: v9` in the configuration the engine loads (if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, there) before deploying: the registry rejects a candidate whose version differs from the configured one. **GBPJPY needs your explicit approval before deploy**: removing `require_explicit_role: true` from its override would not keep it quiet (the role is now satisfiable), and there is no observe-only mode. Rollback: revert the PR (v8); ids change back once and GBPJPY goes silent again.
- **T1.1: Key Level target basis (v8).** `keylevel.target()` took the nearest liquidity pool at least `minimum_target_distance_atr` (1 ATR) away and, with none, a fixed 2R of the structural risk, labelled `fixed_reward_risk`. Replay of the last 5 days on XAU, EURUSD, GBPUSD and USDJPY (1,817 evaluations, 1,142 distinct candidates) found: 24% of the "unswept" structural targets were pools price had already traded beyond (the pools are never filtered for a sweep); 12% skipped over a nearer unswept pool (1 ATR is not a room measure, it is also how the candidate's own wall was kept out); 4% published the fixed fallback although an unswept pool stood inside its path; and the 2R was taken of the structural stop although execution widens a tighter FX stop to the instrument floor (GBPUSD 5 structural pips trade 15). The target is now the nearest unswept opposing pool strictly ahead of the entry (own wall and a tick-or-5%-ATR glue excluded) at any distance, else `fallback_target_r` x the effective risk (`StopBudget.EffectiveRisk`: the structural distance or the floor); no candidate is refused for room (the package contract, unchanged), the invalidation, entry band, stop budget, `StructuralID` and the quality dimensions are untouched, `room_r_effective` joins the quality measurements. **Active behaviour change:** Key Level opportunities carry different `targets` and `target label` (463 of 1,142 replayed candidates changed: 367 pool to another pool, 42 fallback to a real pool, 5 swept pool to fallback, 49 fallback re-priced); `key_level` is v8, so opportunity ids change once at deploy. **Orders are unchanged:** for the fixed-ratio packs (all instruments) the Go target is provenance and the 1R/2R ladder comes from the pack, so orders, volume and exposure do not change. The execution policy reads the target only for an advisory room note: replayed through the real adapter, admission and policy, all 1,142 candidates are admitted before and after (1 adapter rejection in both), and `policy_target_room_insufficient` (a preference note that denies nothing) now appears on 64 of them (5.6%), where the fixed fallback used to hide a close pool. `minimum_target_distance_atr` is removed from `analysis.strategies.key_level`. Other strategies, Algo Bot and cTrader are untouched (replay: every other strategy byte-identical on all four symbols). **Operator note:** if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, set `analysis.strategies.key_level.version: v8` and delete `minimum_target_distance_atr` **before deploying**: the registry rejects a candidate whose version differs from the configured one, so a v7 value would stop Key Level from publishing (the extra key itself is ignored). Rollback: revert the PR (v7); ids change back once.
- **Q1.1: durable market data and forward outcome labels (built, not installed).** New `algo-bot/app/research/` and three tools make every Go opportunity, executed or not, evaluable later; nothing is enabled, started or created in production by this change. (1) **Bar archiver**: an opt-in supervised task (`runtime.market_data_archive.enabled`, default false, block added to `config/runtime.yml`) copies the feed's closed bars (M1, M5, M15, H1) and per-minute quote spread statistics from Redis into new Postgres tables `market_bars`, `market_bar_revisions`, `market_quote_minutes`; read-only toward Redis (one health hash `research:bar_archive:health`), idempotent, restart-safe (a notification is only a hint; series are read from the last stored bar on), gap-detecting (scheduled closures vs unexplained missing bars), bounded (dirty-set and quote-minute caps), with explicit retention (`retention_days`), backoff and a health record. (2) **Outcome labeller** (`python -m tools.outcome_labeller`, operator-run): hypothetical replay of each opportunity's published entry band, stop and target on the stored M1 bars into `opportunity_outcome_labels`: earliest permitted execution time, bid-based fills with an explicit spread assumption, `unfilled_touched` / filled / `tp` / `sl` / `ambiguous_*` / `open_*` / expired / invalidated, a touch timeline and the live 1R / break-even / 2R ladder view, strategy id, quality score, model version and components, config fingerprint and thesis key carried through, never mixed with `auto_trade_results`. (3) **Research command** (`python -m tools.research_quality`, read-only): one first-publication-per-thesis population, walk-forward within-strategy quality bands, neutral vs top-half vs bottom-half vs budget-matched neutral selection, day-cluster bootstrap. (4) `python -m tools.research_data` for `init-schema`, `status`, `gaps`, `prune`, `seed-from-redis`. Go, detectors, quality weights, confluence gates, sizing, execution and `quality_ranking: false` are untouched. See `docs/research-data.md` for the architecture, schema, retention, storage estimate (about 1.8 GB at steady state), gap recovery, methodology, validation, rollout, rollback and the limits of OHLC-based fills. **Operator note:** if `config/runtime.yml` is rendered from `st-mich43l/ansible-library`, add the `market_data_archive` block there before enabling it; with the key absent the archiver does not start. Rollback: `enabled: false`, restart algo-bot; `DROP TABLE` the four tables to remove the data.
- **PR-S4: two new XAU scalp strategies, live on demo: Range Scalp and Impulse Retrace Scalp (owner decision 6 Nov 2026).** Two Go-native strategies in the M1 scalp lane (catalog `m1_scalp`: stop 30-70 pips, a wider stop is refused, 1R / break-even / 2R exits, 80-pip opposite separation, no confluence floor); live, with no shadow or observe-only mode (standing rule of 2026-10-14). **`range_scalp` v1** (`docs/strategies/range_scalp.md`): inside an M5 range that is going sideways (efficiency below 0.30, 2-6 ATR wide), an edge probe that closes back inside the inner 80% is faded at market; stop beyond the probe or the range edge, target 2R, at most one signal per 6 bars and 8 per trading day. **`impulse_retrace` v1** (`docs/strategies/impulse_retrace.md`): after one M5 bar with a body of at least 2 ATR, the first retrace to the bar's midpoint is traded in the impulse direction (limit band, stop beyond the bar's origin, target 2R, expires 60 minutes after the bar closes); every session, no clock, session or MAD condition. `impulse_pullback` is unchanged. Wiring: registry, factories, stop envelope (`stopEnvelopeM1Scalp`), scalp lane (`scalpLaneExtras`), trading-day rollover for the daily cap, MAD key; Algo Bot names, catalog profiles (Range Scalp market / regimes chop-range-unknown, Impulse Retrace limit / any regime), adapter scopes (M5, no reaction required), provenance, `scalp_outcome` key `range_scalp` (the `_scalp` suffix is no longer stripped from it), funnel log. The adapter now derives the scalp R ladder for every `m1_scalp` strategy from the catalog and keeps the 2R rung within a one-pip rounding tolerance (a 2R target publishes as about 1.99R after pip and tick rounding, which had reduced every scalp ladder to 1R only; this also applies to Impulse Pullback). **C# change (the PR brief expected none):** `TradePlanRuntime.cs` `ScalpStrategies` (a name list that decides the same-direction stacking exemption) gains both display names; without it the executor would have refused a second same-direction plan that Algo Bot allows. Replay of the real XAU M5 capture (29 Oct - 6 Nov): Range Scalp 42 candidates (4-9 a day), Impulse Retrace 6 (2 Asia, 2 London, 2 NY); all 48 pass the adapter, admission and execution policy with the 1R/2R ladder; outcomes were not simulated. **Expected performance is negative net of spread** per the owner-supplied research in the strategy cards (net E[R] about -0.11 and -0.12 out-of-sample); these are owner-directed live demo experiments. New strategy ids, so new opportunity ids; no existing id changes. **Operator note:** if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, add the two `analysis.strategies` blocks there before deploying (analysis-engine fails closed on a catalog entry it cannot find); deploy analysis-engine, algo-bot and ctrader-engine together. Rollback: `enabled: false` on both blocks (and revert `TradePlanRuntime.cs`).
- **Scalp-lane strategies skip the global confluence floor (owner decision 6 Nov 2026).** `static_admission_failure` in `worker.py` refused any Go setup with confluence below `auto_algo.actionability.gates.min_confluence` (2). The Go confluence score is the zone-reaction rubric; Impulse Pullback has no zone reaction and scored 1 star on every opportunity since 21 Oct (7 of 7 since 28 Oct, e.g. the 5 Nov 18:18 BUY, blocked at 18:20 with `confluence_below_minimum`), so it could never trade. The floor is now skipped for the scalp lane (`is_m1_scalp_match`: catalog `m1_scalp` trait, today Impulse Pullback Scalp and Momentum Chase Scalp); every other strategy keeps it, and the per-strategy `min_confluence` in the catalog stays an advisory note. Also fixed: a terminal admission refusal now records `scalp_outcome ... admission_rejected:<code>` (it was missing, so the outcome defaulted to `waiting_retest_expired` at expiry). Also: an M1 scalp may chase past its band only by the headroom left under `scalping.stop.maximum_pips` (`scalp_stop_headroom_pips`), because a chase lengthens the stop from the worst entry; before, a setup with a 65-70 pip stop was refused as `stop_exceeds_go_invalidation_envelope` the moment price ran past the band (replay of the 5 Nov data: 1 of 5 setups), now it waits for the retest. The scalp room rule is unchanged (own corridor target, at least 1R; owner decision 6 Nov 2026: no extension to non-scalp structural targets). No config key changes; algo-bot restart only. Detection is unchanged and still strict (4 ATR displacement); expect few trades. Rollback: revert `worker.py`.
- **XAU risk follows equity: 5% to $5,000, 2% from $6,000 (owner decision 6 Nov 2026).** The XAU pack (`xau_fixed_4r_v1`) gets `sizing: {mode: risk, risk_percent_by_equity: [{500: 5.0}, {5000: 5.0}, {6000: 2.0}]}` (linear between points; below $500 the owner equity table stays). The plan builder resolves the percent from the live account equity, takes the separately-sized risk leg's loss at the stop out of it (so the total at the stop is the tier) and publishes `sizing.mode: risk` with the remainder as `risk.risk_percent`; the existing executor `risk` mode sizes the ladder. The risk leg keeps its own fixed lots. Example at equity $1,208.53: 5% total = $60.4, 70-pip stop -> 0.07 lot main + 0.05 lot risk leg (was a flat 0.12 lot, ~7%). When the equity is unknown the plan falls back to the equity table. Rollback: delete the `sizing` leaf from the XAU pack. **The XAU entry ladder is now 60% / 20% / 20% over three prices one price unit (1.00 USD) apart** (was 80/20 over two prices; `execution_route._xau_price_ladder`): the first leg at the proximal edge or the live quote, the others 1.00 and 2.00 deeper toward the far edge, the step shrinking to half the depth in a shallow zone (two legs, 60/40, under 0.40 depth), and `trade_plan_builder` drops the deepest legs when the volume cannot give every leg 0.01 lot. **Manual `/algo` now uses the same XAU ladder and the same pack risk sizing** (`manual_plan.py`; XAU 5% -> 2% by equity with the risk leg inside the total, FX 2% of equity, replacing the equity table x risk multiplier); the owner's zone is the ladder's span, a single-price zone runs toward the stop and never past halfway to it, non-XAU manual ladders keep 80/20. The ladder lives in `xau_ladder.price_ladder`, shared by auto and manual; `trade_plan_builder.pack_risk_sizing` / `fit_entry_legs_to_volume` are shared too.
- **FX default risk is 2% of equity per trade (owner decision 6 Nov 2026).** FX plans were sized by the flat equity table x 1.5 (0.18 lot at equity $1,000-$2,000 on every pair), which risked 1.6-3.7% depending on the stop. The two FX packs (`fx_usd_major_fixed_2r_v1`, `fx_jpy_cross_fixed_2r_v1`) now carry `sizing: {mode: risk, risk_percent: 2.0}` and the plan builder (`trade_plan_builder.py`) publishes `sizing.mode: risk` and `risk.risk_percent: 2.0` for them; the existing executor `risk` mode (`RiskLots`) sizes lots = equity x 2% / (stop pips x pip value per lot), floored to the broker step. Example at equity $1,208.53: EURUSD 12-pip stop 0.20 lot, 20-pip 0.12; GBPUSD 15-pip 0.16, 25-pip 0.09; USDJPY 18-pip 0.21; GBPJPY 22-pip 0.15, 35-pip 0.09. XAU keeps the equity table; M1 scalps keep their own sizing; no C# change. Rollback: delete the `sizing` leaf from the two packs and restart algo-bot.
- **XAU setups always divide their volume (owner rule 6 Nov 2026).** The 03:51 UTC order block BUY (zone 4041.42-4044.42, M15 ATR 7.23) entered the full 0.12 lot at one market price with no risk leg: the XAU zone widening is capped at half the distance to the stop (3.50 USD) and could not reach the zone-fill minimum of 0.5 x ATR (3.61 USD), so `execution_route` fell back to a single market entry. For non-scalp XAU the router now uses the Manual Algo shallow/deep legs whenever they exist and differ (`zone_split` / `market_with_limit_scale`, 80% / 20%), and an in-zone market preference becomes market L1 + limit L2. Plans are multi-leg, so the risk leg applies again. FX (single-best entry) and M1 scalps are unchanged; `zone_scaling.fill_enabled: false` still turns the ladder off. Rollback: revert `execution_route.py`.
- **EURUSD Key Level: at least 3 touches and a sweep of the level (owner decision 6 Nov 2026).** `config/instruments.yml` EURUSD overrides: `analysis.levels.minimum_key_touches: 3` (also raises the touch minimum of the frame levels the other techniques read on EURUSD, as for GBPJPY) and `auto_algo.strategies.reaction.key_level.require_reaction_sweep: true` (the XAU rule, never measured on FX). Live EURUSD Key Level: 51 trades since 2 Oct, 55% full stops, -6.64 R on the 23 with a net R. Replay on 28 Oct - 6 Nov bars: setups 461 -> 165 (stop rate 38% -> 42% of 36 simulated trades), so fewer trades and no measured gain; review after about 100 trades. `require_explicit_role` is not used (every EURUSD setup is role-ambiguous, it would disable the pair). Rollback: delete the two overrides and restart analysis-engine. If production config is rendered from `ansible-library`, set the same two values there.
- **PR-E1: when the structural stop is wider than the instrument cap, enter deeper instead of refusing (6 Nov 2026).** New `strategyutil.StopBudget.Fit`: the invalidation is never moved; if the stop from the proximal edge of the entry band exceeds `max_pips`, the band is cut to the part from which the stop is within the cap (BUY: prices <= invalidation + cap; SELL: >= invalidation - cap, edge rounded to the tick toward the inside). `fvg` v11, `order_block` v11, `supply` v11, `demand` v9, `key_level` v7 and `confluence_zone` v4 publish the cut band with evidence `stop_budget_deep_entry` and the measure `deep_entry_pips`, room and target recomputed from the new proximal edge; a band whose far edge is still beyond the cap, or a cut band narrower than `deep_entry_minimum_width_pips` (new key under each instrument's `stop_envelope` in `config/instruments.yml`: XAU 3.0, FX 0.5; absent = deep entry off), is refused as before. Opportunity ids change once at deploy (version bumps). The eight other legacy-family strategies keep `Apply`. Algo Bot and cTrader are unchanged: the plan is built from the candidate's entry band and invalidation, so the ladder, the activation test (quote inside the band, no chase for zone strategies) and the `stop_exceeds_go_invalidation_envelope` check already work on the cut band. **Operator note:** if production config is rendered from `st-mich43l/ansible-library`, its group_vars need `deep_entry_minimum_width_pips` for every instrument and the six versions before deploy. Rollback: revert the PR; the strategies go back to `Apply` (refuse).

- **PR-S3: Impulse Pullback v4, the stop outside the M5 noise (5 Nov 2026).** The stop is now behind the deeper of the reference and the pullback's own confirmed extreme, with a buffer of `max(buffer_m5_atr_multiple 0.5 x M5 ATR, 1.5 x maximum_spread_pips)` (new key in `analysis.strategies.impulse_pullback`); the M1-ATR buffer only sizes the entry band. `auto_algo.strategies.scalping.stop` is 30 to 70 pips (was 12 to 45): a wider stop is refused, never tightened. v3 was stopped out on 5 of 5 real-M1 opportunities within 3-13 minutes. Algo Bot fallback defaults for the scalp stop in `protective_stop.py` follow (30/70); `tools.capture_bars` gains `--m1`; `docs/operations.md` documents a daily M1 export. Detection, target rule, expiry and the scalp opposite separation are unchanged. Rollback: `scalping.stop` back to 12/45 and revert `impulsepullback.go` plus the version.
- **PR-F1: unblock the zone setups (5 Nov 2026).** (1) **Room obstacles come from the structure frame only** (`fvg` v10, `order_block` v10, `supply` v10, `demand` v8): the unbroken 2-bar fractals of the M5 execution frame no longer count as obstacles in `geometry.go` `obstacles()`; the zone's M15/H1 pivots and the impulse extreme still do, and `no_target_room`, `entry_at_leg_extreme` and the targets are unchanged. (2) **FVG prior sweep is evidence again** (`analysis.strategies.fvg.require_prior_sweep: false`): the sweep is still measured and published (`m5_fvg_prior_sweep_<kind>`, `prior_sweep`), it refuses nothing, and becomes a gate only after at least 150 forward-labelled FVG outcomes show it helps. (3) **`asia_range` v2: `maximum_range_atr` 9** (was 6): the M15 ATR at London open is deflated by the Asia session, so live ranges of 6.7 and 7.6 were refused as `range_too_wide`. Opportunity ids change once at deploy (version bumps). If production config is rendered from `ansible-library`, set `require_prior_sweep`, `maximum_range_atr` and the versions there before deploying. Rollback: `require_prior_sweep: true`, `maximum_range_atr: 6.0`, revert the four `geometry.go` files.
- **Repository slimmed (owner decision 2026-11-05).** All tests and test data are removed: Go `*_test.go` and `analysis-engine/test`, `analysis-engine/testdata`, `algo-bot/tests` (with `pytest.ini`, `requirements-dev.txt`), `ctrader-engine/tests`, and the whole `tradingview/reference` model suite; also the one-off research scripts under `algo-bot/tools` (only `capture_bars.py` stays), the measurement notes under `docs/strategies` (stop budget, reaction-anchored stop, HTF zone structure, order-block definition, key-level sweep-first, liquidity sweep and structure, shared structure evidence, Confluence Zone v3 spec) and `.cursor/rules`. The Autotrade Integrity workflow now only builds (`compileall`, `go build` + `go vet`, `dotnet build`) and validates `docker-compose.yml`. Runtime code and configuration are unchanged; `go mod tidy` drops the test-only `jsonschema` dependency. The strategy cards still mention some of the removed tests and measurements.
- **`shock_retest` v2 can publish; why `asia_range` has published nothing live** (`docs/strategies/shock_retest.md`, `asia_range.md`). **shock_retest v2**: v1 entered at the 50 percent retracement with the stop behind the leg origin, so its technical reward:risk was below 1 by construction and it refused every confirmed retest (`no_target_room`; on the seven real XAU captures: 0 published, 14 refused). v2 puts the invalidation behind the retest's own rejection extreme (the lowest low from the first entry into the band to the confirmation, never inside the band: the 61.8 percent far edge when that extreme is above it, label `retest_extreme_lost`) and the target at the shock extreme (`shock_extreme`) or, when that leaves less than `minimum_target_r` of room, the 1.272 extension of the leg (`shock_extension_1272`), else `no_target_room`; the stop budget, shock, settle, band, first retest, confirmation, factors and `counter_shock` are unchanged. Replay: 11 sightings = 5 distinct setups (14 Sep SELL, 29 Sep BUY, 7 Oct SELL, 8 Oct BUY, 12 Oct BUY), technical risk 33 to 69 pips, first target 2.4R to 3.8R of the executed stop, none after 14 Oct. `config/analysis.yml` `shock_retest.version` v2 (no key added or removed); opportunity ids change once at deploy. **asia_range**: not the clock change (a test builds a morning on each side of 25 Oct and 1 Nov with the engine's real calendar and publishes a London raid on all four; no code change needed) but the range test: in the live days since 29 Oct the Asia ranges were 6.7 and 7.6 M15 ATR against a maximum of 6 (`range_too_wide`) and, on 2 Nov, 5.6 with no valid episode; `maximum_range_atr` is unchanged (owner decision). New `strategy_refused{strategy="asia_range", reason}` (`strategy.RefusalReporter`, once per distinct refused episode). New real capture `testdata/scalpwindow-xau-20261103.json` (read-only export of the production Redis bars) and `test/scalpstrategies` now replays every XAU capture, reports published counts and refusals per data set, and `TestAsiaRangeDayByDay`. Regenerated goldens (reviewed): `replay-go-xau-20260921.meta.json` (135 to 136 discovered: the one shock_retest setup), and the Confluence Zone other-strategies baseline and replay results for the two XAU captures that contain shock setups (161 and 389 sightings; with shock_retest excluded the candidates equal the old baseline exactly, so only shock_retest changed). If `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, the `shock_retest` `version` changed (that repository was not edited). The recorded certification row for `shock_retest` in `algo-bot/tools/data/ae-quality-replay-results.json` (RECONSTRUCT, "publishes nothing") is a dated artifact and was not regenerated.
- **Scalp lane (owner decision 2026-11-03).** (1) **Opposite exposure by lane**: `config/instruments.yml` XAU `exposure.opposite_position` gains `scalp_minimum_separation_pips: 80` next to `minimum_separation_pips: 150`; an incoming scalp-lane trade (the Algo Bot catalog's `m1_scalp` trait, `strategy_catalog.exposure_lane`, today only Impulse Pullback Scalp) needs 80 pips from every opposite group (`xau_scalp_opposite_too_close`), every other trade keeps 150 (`xau_opposite_position_too_close`), FX never allows an opposite position in any lane. The key is required with `allowed: true` (positive, at most the standard minimum) and forbidden with `allowed: false`, in both `OppositePositionPolicy` parsers; missing fails closed. TradePlan V8 gains the optional `exposure_lane` (`scalp` | `standard`, absent = `standard`; `contracts/autotrade` schema fixtures updated), set by the Algo Bot from the catalog; `OppositeExposureFence.Evaluate` applies the same rule and refuses an unknown lane (`opposite_exposure_lane_unknown`). **Deploy: Python and cTrader together, or cTrader first.** (2) The opposing-structure bypass follows the lane instead of a name list; Impulse Pullback behaviour is unchanged (pinned by a test). The same-direction rule and `thesis_already_owned` are untouched. (3) **No silent scalp drops**: every Go opportunity of the scalp lane ends in one logged and counted outcome (`scalp_outcome ...` log line, Redis `scalp:metric:outcome:{strategy}:{terminal}`; `plan_published`, `admission_rejected:<code>`, `waiting_retest_expired`, `invalidated_before_entry:<reason>`, `activation_rejected:<code>`, `stale_on_arrival:<verdict>`, `adapter_rejected:<reason>`). Production 3 Nov 2026: ten Impulse Pullback opportunities in 26 days left no order attempt and no Algo Bot log line. (4) **Impulse Pullback measured on real M1** (`analysis-engine/test/ipreplay`, new capture `testdata/scalpwindow-xau-20261103.json`, read-only export of the production Redis bars): the replay reproduces the four 2 Nov production opportunities by id, and all 5 simulated fills as configured are stopped within 13 minutes (7 of the 8 setups at 3 ATR); the expiry (15/60/120) changes nothing and a 3 ATR displacement adds three setups. Publish counts and simulated outcomes, not P&L (`docs/strategies/impulse_pullback.md`). No `analysis.yml` value changed. **Operator note:** `instruments.yml` gains a key; if production is rendered from `st-mich43l/ansible-library`, its group_vars must gain `scalp_minimum_separation_pips: 80` for XAU before deploy or the strict loaders fail closed (that repository was not edited, and the checked-out branch carries no `opposite_position` key to compare).
- Add the standalone ApexVoid Price Action v2.0 Pine Script under `tradingview/` for discretionary chart analysis. It keeps internal and external structure separate, distinguishes wick sweeps from close-confirmed BOS/CHoCH, tracks OB/FVG/supply-demand lifecycle and POI actionability, and offers optional confirmed HTF context. It is not loaded by the trading services and does not alter automated execution.
- `fvg` v9 requires a prior liquidity sweep and `order_block` v9 computes its structure breaks causally; BOS/CHoCH and the sweep become measured evidence (`docs/strategies/liquidity-sweep-and-structure.md`; research of 31 Oct 2026, owner decision: the FVG sweep is a gate on demo, confirmed from forward labels). **fvg v9**: a gap whose impulse (its first candle, `sweep_lookback_bars: 6` before it) was not preceded by a sweep of a swing low/high, the previous day's low/high or an Asia/London low/high in its favour is refused as `no_prior_sweep` (`require_prior_sweep: true`; `false` keeps the test and publishes it as evidence, which makes v9 decide exactly as v8). Evidence `m5_fvg_prior_sweep_<swing|pdl|pdh|session>` and `m5_fvg_break_bos` / `m5_fvg_break_choch`; quality measures `prior_sweep`, `sweep_depth_atr`, `sweep_reclaimed`, `break_kind`; none is a confluence factor, a score dimension or a ranking input. **order_block v9**: the package computes its own causal breaks (a swing joins the reference set when confirmed; BOS against CHoCH by the structure as of the breaking bar) for the block definition, the `rejection_choch` confirmation and the structure score, instead of the frame's shared look-ahead-dated ones; a block exists from the close of the structure bar at which its break became knowable. Evidence `m5_order_block_break_bos` / `_choch` and `m5_order_block_prior_sweep_<kind>`; measures `break_kind`, `prior_sweep`, `sweep_depth_atr`; no gate. New Go counter `strategy_feature{strategy, feature, value, structure_timeframe}` per created opportunity (`prior_sweep`, `break_kind`) and `strategy_refused{reason="no_prior_sweep"}`. `legacyread`'s shared `frame.Breaks` is untouched (supply, demand, confluence zone). Opportunity ids change once at deploy (version bump). New keys `require_prior_sweep` (fvg), `sweep_lookback_bars`, `sweep_pivot_bars`, `sweep_level_max_age_bars` (both). Rollback: `analysis.strategies.fvg.require_prior_sweep: false` (the evidence keeps flowing), or revert. Measurements: `test/sweepbos` (published counts against the vendored v8: the gate removes 72 of 316 FVG setups, order block setups are identical, 157 of 406 blocks change BOS/CHoCH kind), `test/aequality` + `algo-bot/tools/sweep_split.py` (simulated outcomes split by sweep and break kind). **The research's FVG sweep benefit did not replicate**: FVG with a sweep was -0.16 R at 1R against +0.13 R without (p = 0.14); the gate stays on by owner decision and is decided after forward labels.
- Docs describe the system as it is, with Mermaid diagrams (no runtime change). Removed the one-off audits, investigations and result dumps whose conclusions already live in code, config and this file (`docs/architecture/`, `docs/risk/`, the Q3/Q5 quality, AE certification, arbitration, independence, attribution and Fade Scalp purge reports, every `*-results.json`); they stay readable with `git show f02d62f:<path>`. New `docs/README.md` and `docs/analysis-engine.md`; `architecture`, `execution`, `configuration`, `redis-contract`, `transport/kafka`, `strategies/README` and `strategies/order_block` gain diagrams and lose stale facts (12 strategies, no containment anywhere, XAU stop 50-70, live Kafka consumer, production reads the repo `config/` tree). Data that tests and tools read moved out of `docs/`: `analysis-engine/testdata/confluence-zone-v3-{replay-results,sensitivity}.json` and `algo-bot/tools/data/` (`ae-ground-truth-results.json`, `ground-truth-hand-marked.json`, `ae-quality-replay-results.json`, `ae-strategy-matrix.yml`).

### Fixed
- `demand` v7 owns its mechanism, `supply` v9 and `demand` v7 own their zone score and read premium/discount on a corrected dealing range (`docs/strategies/demand.md`, `supply.md`, `premium-discount.md`; review of 30 Oct 2026). (1) `demand` leaves the shared confirmation spine: zones on M15/H1 only (M5 zones are gone), the same room rule as supply (`no_target_room`), `strategy_refused{strategy="demand"}`, and no competition with supply: master took the best decision of the bar across supply AND demand zones and published it only if it was a BUY, so a stronger supply reaction suppressed a demand setup (supply v7 removed the mirror). (2) The zone score that sets the stars is copied into each package and scores only its own zones from facts read off the frames (a test replays every capture and shows the copy reproduced the shared score exactly before anything changed: 1,077,341 supply and 2,720,576 demand zone scores, zero differences); the higher-timeframe point now compares a zone with the strategy's own zones on the frames above, not with every zone of every technique. (3) Premium/discount: the shared reading used the dealing range chosen around current price and, when price had left every swing pair, the last opposing pair (position clamped to 0 or 1); the new reading builds the range on the zone's own structure frame from its last confirmed swing high and low (`structure_pivot_bars`) extended by every high and low since, so it always contains price. Still only a score input (`pd_position_score`, 2), never a gate; evidence `m5_supply_zone_premium` / `m5_demand_zone_discount`, quality `pd_position`. `strategyutil.PremiumDiscountAllows` is deleted (no production caller). Config: new `structure_timeframes`, `displacement_atr_mult`, `momentum_body_fraction`, `maximum_entry_atr`, `confluence_floor`, `fibonacci_enabled`, `minimum_target_r`, `fallback_target_r`, `obstacle_pivot_bars`, `structure_pivot_bars`, `pd_position_score` in the `demand` block (and the last two in `supply`); `higher_timeframes`, `minimum_strength` and `minimum_target_distance_atr` are gone from `demand`. Operator note: opportunity ids of supply and demand change once at deploy (the strategy version is part of the id); if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, the `supply` and `demand` blocks changed shape (that repository was not edited).
- Candle windows (`docs/analysis-engine-windows.md`; review of 30 Oct 2026, fvg/order_block/supply v8): (1) a structure found on M15 or H1 stayed tradable only while its origin was inside the 150-bar (12.5 h) M5 window, so an H1 zone from yesterday could never trade today; `fvg`, `order_block` and `supply` now keep it for as long as its own frame holds it (identity and `formed_at` from the origin bar's time, the leg/departure extreme read by time), `demand` is unchanged until its own rebuild; (2) the session levels (PDH/PDL, session extremes, PWH/PWL) were computed from the same 150-bar slice, so "yesterday's high/low" at 08:00 UTC was the extreme of 19:30-21:00 only: they now come from each frame's whole in-memory history (weekly levels from H1's 500 bars); (3) new Go counters `analysis_history_short` and `analysis_history_gap{symbol,timeframe}` report a short or holed history and never block an evaluation. `engine.WithFrozenWindows` (implied by every frozen-Python parity replay) reproduces the old windows; no parity golden changed. The detection windows (`legacy_read.window_bars`) and the feed are unchanged. Operator note: opportunity ids of fvg/order_block/supply change once at deploy (the strategy version is part of the id); no `config/` key a deployment sets changed except `version`.
- `supply` v7 owns its mechanism (`docs/strategies/supply.md`; program "every strategy owns its own mechanism", PR-3): the package no longer uses the shared confirmation spine and shares no code with `demand`. Zones are found on M15/H1 only (`structure_timeframes`; M5 zones are gone, M5 confirms and executes), the confirmation is unchanged (five patterns, `reaction_lookback_bars` 3), an entry with no room to the nearest opposing structure below is refused (`no_target_room`, `minimum_target_r` 1.0) and the target is that structure (`nearest_opposing_structure`) or `fallback_target_r` x the risk. v6 took the best decision of the bar across supply AND demand zones and published it only if it was a SELL, so a better demand reaction suppressed a supply one; v7 selects among SELL zones only. Refusals are counted as `strategy_refused{strategy="supply",reason}`. Config: `analysis.strategies.supply` is the strategy's whole block (new `structure_timeframes`, `displacement_atr_mult`, `momentum_body_fraction`, `maximum_zone_atr`, `maximum_entry_atr`, `confluence_floor`, `fibonacci_enabled`, `minimum_target_r`, `fallback_target_r`, `obstacle_pivot_bars`; `higher_timeframes`, `minimum_strength` and `minimum_target_distance_atr` are gone). Operator note: opportunity ids change once at deploy (the strategy version is part of the id); if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, the `strategies.supply` block changed shape (that repository was not edited).
- `order_block` v7 owns its mechanism (`docs/strategies/order_block.md`; program "every strategy owns its own mechanism", PR-2): the package no longer uses the shared confirmation spine. Blocks are found on M15/H1 only (`structure_timeframes`; M5 blocks are gone, M5 confirms and executes: all four production blocks of 28-29 Oct 2026 were M5 blocks), the confirmation is unchanged (five patterns, `reaction_lookback_bars` 3), and an entry with no room to the nearest opposing structure is refused (`no_target_room`, `minimum_target_r` 1.0); the target is that structure (`nearest_opposing_structure`) or `fallback_target_r` x the risk. Refusals are counted as `strategy_refused{strategy="order_block",reason}` (replaces `ob_definition_refused`; reasons `ob_closed_through`, `no_target_room`). Config: `analysis.strategies.order_block` is the strategy's whole block (new `structure_timeframes`, `displacement_atr_mult`, `minimum_target_r`, `fallback_target_r`, `obstacle_pivot_bars`, `maximum_entry_atr`, `confluence_floor`, `fibonacci_enabled`; `higher_timeframes`, `minimum_strength`, `minimum_zone_atr` and `minimum_target_distance_atr` are gone; `confirmed_break_buffer_atr` is kept because the engine's withdrawal of a published block reads it too). Operator note: opportunity ids change once at deploy (the strategy version is part of the id); if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, the `strategies.order_block` block changed shape (that repository was not edited).
- `fvg` v7 owns its mechanism (`docs/strategies/fvg.md`; program "every strategy owns its own mechanism", PR-1): the package no longer uses the shared confirmation spine. Gaps are found on M15/H1 only (`structure_timeframes`; M5 gaps are gone, M5 confirms and executes), a gap is dead once a structure-frame close goes beyond its far edge by `close_through_buffer_atr` of that bar's ATR, the rejection is measured (`wick_rejection` or `engulfing`, nothing else), and an entry is refused when it has no room to the nearest opposing structure (`no_target_room`) or sits at the extreme of a stretched leg (`entry_at_leg_extreme`); the 29 Oct 2026 GBPJPY BUY that v6 published is a regression test and v7 refuses it. Refusals are counted as `strategy_refused{strategy="fvg",reason}` (replaces `fvg_definition_refused`). Config: `analysis.strategies.fvg` is the strategy's whole block (renamed `confirmed_minimum_*` to `minimum_*`, `higher_timeframes` to `structure_timeframes`, new room/extension/confirmation keys; the dead `minimum_strength` and `epsilon_atr_fraction` are gone). Target label is now `nearest_opposing_structure`. Operator note: opportunity ids change once at deploy (the strategy version is part of the id); if `config/analysis.yml` is rendered from `st-mich43l/ansible-library`, the `strategies.fvg` block changed shape (that repository was not edited).
- Three Go-native XAU strategies, enabled and live (`docs/strategies/round_number.md`, `asia_range.md`, `shock_retest.md`; no observe-only, each with its own `enabled` flag): **`round_number` v1** trades stop runs and accepted breaks at gold handles (Osler 2003); **`asia_range` v1** trades London's raid or acceptance of the finalized Asia range; **`shock_retest` v1** trades the first pullback into the 50 to 61.8 percent retracement of a price-defined volatility shock. All refuse a stop above the instrument cap (stop budget), set confluence factors only from measured facts, and share `strategyutil.FindLevelSweeps` / `FindLevelRetest` (round_number, asia_range) and `strategyutil.SessionMomentum` (evidence only: `session_momentum_aligned` / `_opposed`). Algo Bot: three catalog adapters and profiles (the CRT execution profile) and `auto_algo.strategies.technique.<id>.enabled`. **As specified, `shock_retest` cannot publish**: entering at the 50 percent retracement with the stop behind the origin gives a technical reward:risk below 1 (see its spec); `round_number` and `asia_range` publish on real captures. Opportunity ids are new; no existing id changes.
- order_block v6: a block is a block until a close breaks it (`docs/strategies/order-block-definition.md`; production 28-29 Oct 2026, XAU: three order block trades stopped out, -30, -51 and -48 pips). The confirmed order block is now dead for good once ANY close of its own frame after its candle goes beyond its far edge by more than `strategies.order_block.confirmed_break_buffer_atr` (0.1) of that frame's ATR at the close, with no reclaim forgiveness (`notInvalidated` forgave a break that was reclaimed within 6 bars and ignored one inside 0.5 x the median ATR; a wick that closes back inside is still the sweep); `maximum_zone_touches: 2` now applies to order blocks; and a LIVE order block opportunity is withdrawn by the first close of its structure's own timeframe beyond its structural far edge, with the new terminal reason `STRUCTURE_CLOSED_THROUGH` (Go used to retire an opportunity only on a close beyond the STOP or after 24 h, so a 28 Oct SELL block sat 17 hours in `waiting_retest` and filled into the news spike). Replay over the 21 M5 captures plus the production XAU and EURUSD windows of 29 Oct: of 1,315 order block opportunities 842 are refused (706 closed through, 136 touches) and 200 of the 473 published are later withdrawn; the three losing XAU blocks are refused or withdrawn before their fill. **The EURUSD +24 pips winner is also retired**: its own 18:20 close is 0.95 ATR below its low (reclaimed one bar later), so no buffer below 0.95 ATR keeps it, and at 1.0 two of the losers come back; this needs an owner decision (see the doc). Observability: `ob_definition_refused`, `go_opportunity_structure_closed_through`. No Python change and no Python-first deploy (Algo Bot already treats any non-expiry reason code as a terminal invalidation and cancels the plan). Opportunity ids change once at deploy. Rollback: set `confirmed_break_buffer_atr` to 0 and drop `maximum_zone_touches`. The frozen-Python parity replays run without the definition (`WithoutStopBudget` implies `WithoutOBDefinition`); supply_demand, fvg and ifvg are unchanged.
- Fade Scalp is purged, removed rather than disabled (`docs/strategies/fade-scalp-purge.md`; owner decision 2026-10-29, same rule as the Q2 purge of Range Edge, Session Level and Liquidity Sweep). Evidence: 11 XAU candidates in 26 days of which 3 tradable in the scalp band at -0.56 R above random; FX 27 setups at +0.03 R (Q3 validation -0.43 R [-0.82, -0.01] on 27 filled theses); an independent concept test with no robust edge (XAU -0.20 R, 86 events; FX +0.05 R, 283 events); the design duplicates Key Level v6 and CRT; production 18 trades, +0.99 R on 8 with a known R, too few to outweigh it. Removed: the Go strategy, factory and catalog entry (12 strategies remain), its stop-envelope kind and the range-room/instrument-scalp-band plumbing only it used, `strategies.fade_scalp`, `auto_algo.strategies.scalp.fade_scalp_enabled`, XAU `stop_envelope.scalp_min_pips/scalp_max_pips`, the Algo Bot catalog profile and adapter scope, the C# scalp-list entry, its tests, fixtures, 94 detector-oracle decision rows and documentation. A configuration that still names `fade_scalp` fails startup; the display name stays only as a retired alias so stored trades decode. Replay over the 21 M5 captures: 23,044 -> 22,982 opportunities (-62, all Fade Scalp; no other strategy changes). The scalp lane is Impulse Pullback (XAU) only. **Deploy:** drop the three config leaves from the ansible group_vars in the same release.
- A fair value gap is a gap on every timeframe, and the root card says which one (fvg v6, `docs/strategies/fvg.md`; owner report 2026-10-28): since the zone strategies read M15/H1 structure the confirmed `fvg` only required 1 pip, a width cap and not-fully-filled, so M15 and H1 "gaps" of a fraction of their own ATR traded (XAU median gap vs own ATR: M5 34 pips, M15 21 pips with 68% below 0.5 ATR, H1 24 pips with 100% below). The gap is now judged on the bars and ATR of the frame it comes from (ATR as of the candle that completed it, structural width when the entry is clipped): width at least 0.5 ATR, middle body at least 0.5 ATR and half its range, middle candle closing in the gap's direction (`strategies.fvg.confirmed_minimum_gap_atr`, `confirmed_minimum_displacement_body_atr`, `confirmed_minimum_displacement_body_ratio`, the iFVG v3 gap contract, same for every instrument; 0 switches a key off). Replay over the 21 M5 captures: of 1,266 `fvg` candidates **453 (36%) are refused** (XAU M15 75 of 120, XAU H1 11 of 11, XAU M5 4 of 37; FX M15 37%, H1 50%), the 813 others are published with the identical entry, invalidation and target, 11 more real gaps become reachable because a refused gap no longer wins the single-best selection, and no other strategy changes. New counter `fvg_definition_refused` (symbol, timeframe, reason). **Contract and card (display only):** Go publishes an optional `structure: {timeframe, low, high, formed_at}` on the candidate and on `analysis.opportunity.v1` for supply, demand, order block and FVG on every timeframe, and the root card adds `Structure: FVG M15 · 4,152.30–4,154.40 · formed 14:15 UTC` under the setup name, plus `Order zone: low–high` when the plan trades a different band; an event without the block renders as before and no identity, stats key or policy reads it. **Deploy the Python bot before (or with) the Go engine**: its envelope model forbids unknown fields. Opportunity ids change once at deploy. Rollback: set the three keys to 0. The frozen-Python parity replays run without the definition (`WithoutStopBudget` implies `WithoutFVGDefinition`) and pass with no parity golden regenerated.
- Manual signal entry cards in the VIP and public channels now carry the Premium emoji, by forwarding (`premium_emoji.channel_forward: true`, `bot.client.forward_premium_card`). Telegram strips a bot's custom emoji from a channel post and from an edit of one (measured in both channels: 8 tags sent, none kept; also for inline-button icons and `copyMessage`) but keeps them in a message forwarded into the channel, and the forward survives the deletion of its source. So `broadcast_entry` sends each tier's card to the owner's DM, forwards it to the channel, deletes the DM copy and stores the forwarded message's id as the channel post; delete (`delete_posts`) and modify (`replace_entry_posts`: delete, then a fresh forward) work on it because the bot is admin and has the id, and a forwarded message cannot be edited, which the manual flow never does. A forward that did not keep the icons is deleted and the plain card is posted instead, and any failure (no owner id, the forward, the DM send) posts the plain card as before, so a signal is never lost. Visible changes for followers: a "Forwarded from" header on the entry card; replies under it (TP, stop moved, closed trade) stay plain because a forward cannot be a reply. `channel_forward: false` restores the plain post. Owner `/1r` trades are unchanged (already sent to the DM).
- XAU Key Level publishes only after the level has been swept (key_level v6, `docs/strategies/keylevel-sweep-first.md`; owner report 2026-10-28): with the new override-only parameter `require_reaction_sweep` (set for XAU in `config/instruments.yml`, FX unchanged) a confirmed reaction is published only when its lowest low (BUY) or highest high (SELL) between the touch and the confirmation lies strictly beyond the reaction band's far edge, which is exactly when the invalidation is anchored to the reaction extreme; candidates published under the rule carry `key_level_reaction_swept`. Replay over the 21 M5 captures: of 1,074 XAU Key Level candidates 435 are swept and published exactly as before, **638 (59%) are refused**; the 7,813 FX Key Level sightings are identical. Same function, all instruments: Key Level now builds the full candidate of **each** confirmed attempt before keeping the highest-stars published one, so a best-stars attempt refused by the stop budget (v5 chose first and refused after) no longer suppresses an in-budget attempt on another level; 10 more XAU opportunities are published that way. New counter `strategy_key_level_unswept_refused` (symbol, timeframe), apart from `strategy_stop_budget_refused`. Opportunity ids change once at deploy. No Python, stop envelope, floor, cap, ladder, sizing, enablement or other strategy changed; the frozen-Python parity replays run without the rule (`WithoutStopBudget` implies `WithoutKeyLevelSweepRequirement`) and pass with no parity golden regenerated; the replaycapture golden (XAU 21 Sep: 503 -> 399 discovered) and the Confluence Zone other-strategies baseline were regenerated and reviewed.
- Closed-trade reply (Auto `/algo`): the final close no longer carries a `🎯 TP4 +212 pips` line above the closed line. When the last target ended the trade the engine sends only `position_closed`, and the reply used to prepend a recap of that target; the closed line (`🏆 closed • Achieved 212 pips • +5.6R 💸`) already states its pips and R, so the reply is that one line. Targets hit earlier were already announced as their own messages.
- Premium (custom) emoji are now **on by default** (`telegram.presentation.premium_emoji.enabled: true` in `config/telegram.yml`): the auto root card, the manual signal entry and close cards and the closed-trade replies go out with the configured Finance/TON/News/Robo emoji, with the plain emoji as the fallback every other viewer sees. `enabled: false` switches it off. Tests run with it off unless they set the ids themselves (`conftest` autouse fixture).
- Closed-trade line (Auto and Manual `/algo` plans): `🏆 closed • Achieved 105 pips • +2.7R 💸` for a win (pips without a plus sign, one chest for every win whatever its R; it used to be `✅ closed — achieved +N pips` with 1 to 3 💸 by pips), `❌ closed • losing 21 pips • -1.0R` for a loss, `➖ closed • breakeven • +0.0R`. With `telegram.presentation.premium_emoji` enabled the trophy, cross and chest are Premium emoji (trophy TONEmoji, cross NewsEmoji, chest FinanceEmoji) on the close reply only; a Premium refusal is retried plain only when the error is about the emoji, so a bad reply target still falls back to a standalone post as before. The manual signal's close line in the VIP and public channels (`trade_ops.render_result`, sent by the main bot) has the same wording (`🏆 #7 closed • Achieved 70 pips • +1.4R 💸`, `❌ #5 closed • losing 47 pips • -1.0R`, public `🏆 closed • Achieved 70 pips 💸` or `win`/`loss` when pips are hidden), with Premium emoji on its final close reply only (`fanout_update(premium=True)`); the owner's DM acknowledgements share the wording. The manual entry card's `Setup:` line uses the TON golden key (`premium_emoji.ids.setup`). The red 📍 is removed from the manual entry card header (it now starts with the direction icon: `📈 XAU BUY  #3  🔔`). The TP lines are unchanged.
- Root card: optional Telegram **Premium (custom) emoji**, off by default (`telegram.presentation.premium_emoji`, slot -> numeric custom emoji id for the brand, headline, direction, Entry, SL, TP and star icons). The card text the bot stores and edits stays plain; `app/bot/premium_emoji.py` converts the configured emoji into `<tg-emoji>` tags only at the Telegram send and edit of the root card, keeping the plain emoji as the fallback every other viewer sees, and if Telegram refuses the rich card it is resent plain. Telegram renders a custom emoji only for a bot with an additional username bought on Fragment, and only for viewers with Premium. The same ids also dress the manual algo signal entry card in the VIP and public channels (`broadcast_entry`, sent by the main bot; its replies, results and every other message stay plain), and the SETUP FORMING headline uses a magnet. Nothing changes until `enabled: true` and ids are set.
- Root card: the zone strategy is labelled by the side it trades, **SELL · Supply** and **BUY · Demand**, instead of the shared "Supply Demand" (`setup_card.card_setup_label`, used by the published root card and the recovered root card). Display only: the strategy identity, stats, policy keys and every other card are unchanged, and a card already published with the old label still matches its setup.
- Manual-book level attribution (measurement only, no runtime change; `docs/strategies/manual-level-attribution.md`): `algo-bot/tools/manual_level_export.py` reads `manual_signals` inside `BEGIN READ ONLY` (it refuses to run unless the server confirms it) and `analysis-engine/test/manuallevels` attributes each manual entry and stop to the structures the real engine sees (swing levels, zones, pools, trendlines, session/PDH/PWH, round numbers) with a chance baseline and the AE's candidate recall. Finding: the manual book in Postgres is 15 XAU signals since 2026-10-05 (5 in the study's query, all cancelled), every stop is exactly 50 pips, and no level family explains the entries beyond chance except local zones, M15 pools and round numbers.
- Zone strategies find their setup on M15/H1 structure, confirmed and executed on M5 (supply v6, demand v6, order_block v5, fvg v5; `docs/strategies/htf-zone-structure.md`; owner direction 2026-10-24): order blocks and fair value gaps are exported from the M15 and H1 frames (supply/demand already were from M15), `higher_timeframes: [M15, H1]` for all four, and higher-timeframe zones are judged as facts instead of by the higher frame's last close (`IgnoreProximity`; the M5 `EntryValid` check decides proximity), which recovers setups an M5 wick into an H1/M15 zone mid-hour used to miss (M15 supply/demand 2,158 to 2,701 candidates with the fix alone). The M5 population, the confirmation, the stop (whole higher-timeframe zone + M5 reaction extreme + M5 ATR buffer), the entry band, the targets and the M15/H1 windows are unchanged; the stop budget refuses what exceeds the instrument cap. Counter `go_structure_timeframe` (dimensions `strategy`, `timeframe`); the Go evaluation counters gain the `timeframe` dimension. Opportunity ids change once at deploy.
- Legacy strategies respect the instrument stop budget (key_level v5, supply v5, demand v5, order_block v4, fvg v4, flip_zone v5, trendline v6; `docs/strategies/legacy-stop-budget.md`; owner request 2026-10-24, XAU 50-70 pips): the detector now refuses a structural stop wider than the instrument cap (never tightened, entry and invalidation never moved), publishes one inside [floor, cap] with `stop_budget_structural` and one below the floor with `stop_budget_floor`; the same mechanism applies to every instrument with its own envelope. Replay over the 21 M5 captures: XAU 1,458 of 2,734 published candidates (53%) are refused (supply/demand 86-88%), of which Python already rejected 1,282 and **176 (all Key Level) it admitted with a deeper entry**; FX 381 of 9,346 (4%) refused, **215 of them admitted today with a deeper entry**. New counters `go_stop_budget_structural` / `go_stop_budget_floor` (dimension `strategy`) and Go telemetry `strategy_stop_budget_refused`. Opportunity ids change once at deploy. Parity replays run without the budget (`WithoutStopBudget`).
- Reaction-anchored invalidation for the seven legacy-family strategies (key_level v4, supply v4, demand v4, order_block v3, fvg v3, flip_zone v4, trendline v5; `docs/strategies/reaction-anchored-stop.md`): a candidate with a confirmed reaction now publishes `min(structure far edge, extreme of the touch..confirmation bars) -/+ invalidation_buffer_atr*ATR` instead of the structural price alone, which sat inside the confirming wick for 1,481 of 12,080 replayed confirmed candidates (12.3%; strong_reclaim 27.6%, sweep_reclaim 13.1%). Go only: entry, decisions, thresholds, stop floors/caps, sizing and the quality formula are unchanged; the evidence code `invalidation_beyond_reaction_extreme` marks the candidates the reaction extreme set (4,970). Cost: 333 replayed candidates now exceed the instrument stop-envelope maximum and are rejected by the existing `stop_exceeds_go_invalidation_envelope`, and the executed XAU stop widens in 294 (median +$5.85 per trade at 0.12 lots); FX executed stops are mostly unchanged. New counters `go_invalidation_reaction_anchored` and `go_invalidation_reaction_anchored_too_wide` (dimension `strategy`). Opportunity ids change once at deploy (the strategy version is part of the id); the thesis id does not.
- Q5.5 production ground truth and replay fidelity: every published TradePlan now leaves an **immutable plan-time snapshot** in PostgreSQL (`auto_trade_plan_snapshots`, one row per `plan_id` = the fills' and result's `group_id`; opportunity, strategy, technical and executable geometry, stop-floor widening, route, ladder, opposing barrier and the room in executable R, cost assumptions, scoring-model version), written once with `ON CONFLICT DO NOTHING` after the plan is on the stream and never read back by admission or execution; a persistence failure is counted (`plan_snapshot_failed`) and never blocks the plan. Additive table created by `init_db`; no existing column touched, no back-fill; rollback is a revert. Offline `algo-bot/tools/q55_replay_parity.py` compares the replay with production on exactly matched opportunities: FX agrees (production minus replay -0.016 R [-0.19, +0.15], n=58, measured methods, closed from 2026-10-15), the XAU replay entry (limit at the proximal edge) is 16 pips shallower than production's and optimistic (-0.20 R [-0.44, +0.05]; Key Level -0.39 R), and only 4% of replay-admitted FX observations are executed (exposure, ownership, expiry and restarts are not replayed). No replay assumption, admission rule or result of Q5.3 and Q5.4 changed. `docs/strategies/q55-replay-parity.md`.
- Q5.4 executable opportunity quality (investigation, **no runtime change**): technical against executable geometry from the Go invalidation to the room in front of the widened-stop ladder. Of 2,694 replayed FX opportunities the worker would admit, the stop floor binds on 90%, Go's first target lies inside 1R of the executable stop on 65% and the nearest buffered barrier inside 1R on 37%; but the trades each candidate rule would remove did no worse than the ones it keeps (removed minus kept +0.04 R [-0.10, +0.17] for barrier room < 1R, +0.08 R [-0.09, +0.25] for first target < 1R, resolvable about 0.2 R), so no executable-feasibility gate is proposed and `executable_room` stays advisory. No confirmed defect; `fixed_rr_room_insufficient` remains an unreachable branch (fallback unused since 2026-10-14). Adds the offline evaluation `algo-bot/tools/q54_executable_room.py`, fixtures for the stop floor and room geometry, and `docs/strategies/q54-executable-room.md` with the forward-evidence plan.
- Q5.3 quality expectancy validation (`docs/strategies/q53-quality-expectancy.md`, tools `algo-bot/tools/q53_quality_forward.py` and `q53_lineage.py`): the frozen model-v1
  score on a window it had never seen (2026-10-19 to 22, five new captures) separates outcomes by -0.133 R [-0.285, +0.047] (-0.087 [-0.157, -0.017] over all 4,597
  opportunities), the traded groups carry 13 model-v1 scores (7 with a fill-derived R) and cannot validate it, technical reward:risk overstates the executable one on FX
  by 1.5 to 3.5x, and no mathematical or causality defect exists, so no formula changed and ranking stays off. The only code change is `quality_model_version`,
  published in the quality components so an opportunity carries the rule that scored it; the prefix-invariance test now covers the score and every component.
- Q5.2 technical-validity audit (`docs/architecture/q52-technical-validity-audit.md`): the counter-bias exception in `worker.py` that looked like a bypass of
  `opposing_entry_overlap/contained/major_no_room` could never fire (those codes have non-positive room by construction; largest raw room across 7,268 replayed
  rejections -1.0 pip) and is removed, so a structural rejection is final whatever the setup's bias relation; the `candidate_published` lifecycle entry gains
  `measured.executable_room` (room in R of the executable stop, the technical stop, the widening ratio, and how the plan's own ladder sits against the nearest
  barrier; advisory, no decision reads it). Admission is unchanged: 68,476 of 68,476 replayed decisions are byte-identical. The barrier set-aside rules
  (same-wall exemption 24.5% of admissible decisions, shared-boundary glue 7.4%, cross-side reconciliation 8.5%) are measured and left to an owner decision.
- Q5 opportunity quality validation: group performance gains a method-labelled **net R** (additive, nothing rewritten). The ctrader-engine position-closed event carries `volume_weighted_risk_pips` (volume-weighted initial risk of the legs that filled, including the reaction risk leg), and algo-bot stores `weighted_risk_pips`, `net_r` and `result_method` (`fills_v1`, `fill_record_risk`, `legacy_loss_unbooked`, `reconstructed_ladder_v1`, `legacy_highest_tp`) on `auto_trade_results` (three nullable columns, idempotent on re-delivery, never overwritten by NULL). `result_pips` stays the highest TP archived. The analysis-engine `opportunity published` log also carries `quality_overall`, `quality_components`, `config_version` and `config_fingerprint`. Findings, no behavior change: `min_confluence`, `min_reward_risk`, regime, zone-width and target-room preferences are advisory (`preference_allow`) and no quality value gates admission; the October USDJPY and FX Supply/Demand losses are inside their 95% intervals (n=91 and n=62 for the month); the Q2 purge was live from about 2026-10-20 08:10Z, so an earlier report calling all of October pre-purge is superseded. Purged the Q3b/Q4-logic evidence tools, tests and result files that only supported finished PRs. `docs/architecture/q5-opportunity-quality-validation.md`.
- Q4 quality scoring: `Quality.Overall` is now a strategy-specific technical score, the unweighted mean of documented bounded `score_*` dimensions built from measured facts (`internal/quality` plus one `quality.go` per strategy; models `<strategy>.quality.v1`), replacing `stars / 3` (12 distinct values over 11,826 replayed opportunities; now 4,408), Break & Retest's constant 0.75 (config key `published_overall_quality` removed), Key Level's `touch_quality` (touches / 5), and Impulse Pullback's displacement ratio. Missing evidence scores 0, a fixed reward:risk target earns no room, overshoot is penalised, and a constant dimension fails the replay guard. Confluence stars remain a diagnostic and the only quality-based gate. **Informational only**: against matched random entries the new score does not separate outcomes (pooled out-of-sample separation -0.10 [-0.25, +0.04], the stars -0.14), so it is not ready for ranking; `quality_ranking`, `min_confluence` and every acceptance threshold are unchanged. No stop, ladder, sizing, enablement or Kafka field changed. `docs/strategies/quality-scoring.md`.
- Purge of evidence that only supported finished PRs (no runtime change): nine unreferenced `synthetic-xau-m1-capture-*` goldens (their Range Sweep parity tests were deleted on 14 Oct), two unreferenced `contracts/autotrade/*-parity.json` fixtures, the point-in-time P3 execution audit with its tool and test (`execution_audit.py`), the scalp sizing audit, the XAU loss attribution, the XAU enablement review with its unapplied patch (enabled 13 Oct), the two intermediate arbitration result files, and the stored Q3b ledger (regenerable with `q3b_key_level_ledger.py`). References in the strategy docs were updated; nothing a test, runtime path, config or CI step reads was removed.
- Q4: the 22-27 Sep 2026 logic against the Go engine (investigation, no engine change). The Python of those days is `a1c77584` plus five owner-requested analysis changes of 21 Sep; the Go `current` Key Level structure contract (wick-touch levels, CHoCH order blocks) is now proven equal to it (`TestKeyLevelCurrentContractMatchesThePythonOf22To27Sep`, golden `key-level-oracle-sep22-27.json`, 8 captures, 7,395 decisions, 0 mismatches). Findings: the two Key Level contracts agree on 87% of decisions and the rest are indistinguishable from random; Supply/Demand zones touched more than twice are -0.18 R against matched random entries (the 14 Oct cut is supported); no 22-27 Sep M5 data or trade record survives. `docs/architecture/q4-september-logic-recovery.md`, `tools/q4_contract_ab.py`. No stop, ladder, sizing, enablement or Kafka field changed.
- Q3b: September baseline recovery (investigation, no runtime change). The Python Key Level of the profitable-week commit `a1c77584` is now proven equal to the Go engine on every capture in the replay harness (11 more captures, 8,129 decisions, 0 mismatches; `test/keylevelparity`, golden `key-level-oracle-later-captures.json`), the matched Python-vs-Go decision ledger and the stop-envelope counterfactual are published (`docs/architecture/q3-september-baseline-recovery.md`, `tools/q3b_key_level_ledger.py`, `tools/q3b_execution_counterfactual.py`), and `test/aequality` accepts `AEQ_PARAMS` and `AEQ_CONFIG`. Finding: `auto_trade_results.result_pips` is the highest TP archived, not the net result, so September/October comparisons made on it overstate winners; the earlier Sep-vs-Oct performance report was corrected. No stop, ladder, sizing, enablement or Kafka field changed.
- Q3: technical opportunity quality and acceptance validation. Evidence is no longer counted twice or asserted: a sweep of a session level on the reaction's own touch/confirmation candle is the reaction (already credited) and no longer also earns Key Level and iFVG `session_context`
  (only sweeps completed before the touch count); `rejection_choch` confirmations publish wick + CHoCH instead of structural + CHoCH; the constant `reaction` component and the zone candidates' `zone_strength_quality`/`relevance_quality`/`gap_strength_quality` (copies of `Strength = 1` and
  `Relevance = Immediate`) are no longer published, and `Overall` of the resting zones is their freshness/fill quality. `aequality` fails if a strategy asserts a constant as a measurement (documented exceptions only). Fade Scalp exports every considered sweep with the gate that refused it
  (`fadescalp.Analyze`). Replay (17 captures): 11,835 -> 11,826 opportunities (11 Key Level opportunities lose a duplicated session credit). Validation against matched random entries, chronological out of sample: 0 of 143 decision-time splits supported, 3-star slightly worse than 2-star,
  Fade Scalp FX not better than random (disabling it is proposed, not applied), no quantitative ranking shipped; `docs/strategies/q3-quality-validation.md`, `tools/q3_quality_validation.py`. No stop, ladder, sizing, enablement or Kafka field changed.
- Q2 rework: strategy consolidation and mathematical validation. **Range Edge, Session Level and the standalone Liquidity Sweep are purged** (code, registry, configuration, Algo Bot
  adapters, catalog profiles, execution paths specific to them, tests, fixtures and documentation); not even their display names or the C# scalp list remain (persisted records keep their strategy string untouched: every reader passes an unknown name through), and a
  configuration that names one fails startup. Session structure, range geometry and liquidity sweeps remain as shared evidence: `session` places the Asia/London/New York opens and the FX trading-day rollover on
  real market clocks (`analysis.sessions.calendar`, daylight saving), separates finalized levels (`Final`, `AvailableAt`) from developing ones (`State.Developing`), and `strategyutil.SweepsSupporting` reports confirmed sweeps of
  finalized liquidity (one event counted once). `session_context` is now that measured sweep for Key Level, Flip Zone, Trendline and iFVG instead of a constant set on every decision (`frozen_session_context` reproduces the oracle goldens).
  iFVG: the measured session context, an explicit proof that a formation candle never inverts its own gap. CRT: the target is the nearest standing confirmed swing before the opposite range edge, the structure shift's displacement is no longer
  credited twice. Fade Scalp v3: failed continuation, stop beyond the sweep's own extreme, the nearest structural objective (local mean or opposing liquidity) with at least `minimum_reward_risk`, no invented 2R target, measured factors and components.
  Trendline: a reaction must come after the candle that confirmed the line's second anchor. The engine's fallback confluence no longer infers factors from the wording of evidence codes or asserts a session. One shared Wilder ATR window, series validity check and
  mirror replace three copies; the candle ratios live on `market.Candle`. Replay (17 captures): 13,892 -> 11,835 opportunities. No stop, ladder, sizing, enablement or Kafka field changed.
- Q2 opportunity quality. A structure was allowed to be "confirmed" by the bars it was built on: the frozen technique publishers searched the
  last three bars for a touch and a confirmation without asking whether the structure existed yet, so a fair value gap was "rejected" by its own impulse
  candle (69% of the replayed confirmed FVG opportunities, 480 of 695), a supply/demand zone or order block by its own displacement leg (222 of 1,742
  Supply, 252 of 1,894 Demand, 20 of 549 Order Block) and a flip zone by the break bar that made it (194 of 222). Technique instances now carry
  `TouchableFrom` (the bar after the one that completed the structure, the boundary `MarkMitigation` already counts touches from) and Flip Zone uses the
  zone's break index; the frozen behaviour stays reproducible for the oracle golden (`TechniqueSource.FrozenFormationReaction`, `ConfirmedFrozenTechnique`,
  and `test/legacyparity` asserts Flip Zone as a strict subset of the oracle). The confluence factors published for supply/demand/order block/FVG named a wick
  rejection and a structural agreement on every decision and a displacement whenever the zone score was 8; they now name the evidence the confirmation
  showed (stars are unchanged: a scored zone is rated by its zone score). Replay: 14,970 -> 13,892 opportunities (1,168 removed, 90 later reactions appear),
  stars of every kept opportunity unchanged. No stop, ladder, sizing, enablement or Kafka field changed.
- Q1 opportunity quality. Fade Scalp's entry zone took the frozen compat helper's default pip size of 0.1 (gold's) on every instrument, so on EURUSD/GBPUSD
  its band was level +- 0.1 (2,000 pips) and on the JPY pairs 20 pips instead of 2. The helper now uses the instrument's pip size
  (`analysis.legacy_read.compat.pip_size: 0` = the instrument's; the oracle test sets the frozen 0.1). On the 17 production captures 21 of 182 Fade Scalp
  opportunities change (14 disappear, 7 appear); no other strategy moves. `fade_scalp` and `liquidity_sweep` label a fixed reward:risk target
  `fixed_reward_risk` instead of an opposing-liquidity/reversion objective (label only). Findings, FX stop context and matched-random results:
  `docs/strategies/ae-quality-certification.md` section 11. No stop, ladder, sizing, confluence or arbitration change.

### Fixed
- F-7 opposing-zone correctness. (1) The target-room gate no longer hard-blocks on a barrier that lies wholly behind both the zone's proximal
  edge and the executable price: such a barrier (it overlaps the candidate's own band, so it ranked nearest at distance zero) had negative
  raw room, was reported as `opposing_barrier_no_target` ("no positive raw target room") although it is not in the way, and hid any real
  barrier ahead. It is set aside (`shared_boundary_state.behind_entry_excluded`) and the nearest barrier ahead decides; walls the price still
  has to pass, walls that hold the entry and the execution-cost floor are unchanged. On the 17 production captures (76,059 replayed
  opportunities, 28,615 admissible) 369 decisions change, all `opposing_barrier_no_target` -> admitted (349) or -> `room_below_cost` (20, a real
  barrier ahead). (2) `zone.DeriveState` checks structural validity for an untouched zone as well, so a zone price jumped over without trading
  inside it is `invalidated`, not `fresh` (2 of about 343,000 live zone observations; no decision changes).

### Added
- F-7 opposing-barrier provenance (diagnostic only, no trading decision changes): each published barrier now lists the original V2 zones it
  is the union of (`members`: id, timeframe, own band, state, touches, strength, origin/created/last-touch time; unknown fields absent),
  and a target-room rejection records `measured.opposing_barrier` (barrier, member count and ids, room, the decisive member) in the
  route outcome and the existing `v8 build rejected` log line. Barrier bands, tiers, scores, touches, order, admission decisions and
  TradePlan V8 are unchanged (verified bar by bar against master on every production capture, `analysis-engine/test/f7barrier/compare_decisions.py`).
  A malformed `members` entry is dropped on its own and never makes the book unavailable.

### Fixed
- Opposing-barrier zone book: a missing, expired, stale (older than 600 s), malformed, unsupported-schema or otherwise untrustworthy
  Go zone book no longer reads as "no opposing structure". `worker._publish_trade_plan_v8` used to continue with `()` when
  `go_zone_book` returned `None`, so a Redis outage, an expired key or a restarting engine let new autonomous plans bypass the
  opposing-barrier and target-room gate entirely. The reader now classifies every read as `AVAILABLE_WITH_BARRIERS`,
  `AVAILABLE_EMPTY` (an explicit `barriers: []`) or `UNAVAILABLE`, validates strictly (one bad barrier makes the whole book
  unavailable instead of being dropped), checks `generated_at` freshness, and a new initial plan on an unavailable book is
  **held** (route outcome `opposing_barrier`/`waiting`/`zone_book_unavailable`, intent retained, nothing claimed, retried each cycle
  until the match expires; metric `zone_book_unavailable`). Existing positions are not touched. The Go zone book also publishes
  `schema_version: 1` (additive). **Behaviour change on deploy:** while the engine is restarting or its book is older than 600 s,
  new plans wait instead of publishing.

### Changed
- F-7 opposing-barrier ground-truth investigation (`docs/architecture/f7-opposing-barrier-ground-truth.md`, tools `analysis-engine/test/f7barrier/`; no runtime
  change): the real Algo Bot admission rules replayed against the frozen scanner book (A), the frozen TradePlan-time book (B) and the Go book (C) on 2,956
  production events. The block-rate gap is the touch rule (frozen: first touch spends a zone, 12.9% of 2,852 rejections blocked; Go: held until 30
  retests, 96.6%; Go zones under the first-touch rule, 17.0%), the books still disagree on which events they block, neither matches independent structural
  labels better than chance, and only thin-room blocks are informative in a hypothetical outcome race (-0.22R, CI -0.36..-0.07). No barrier-source change is proposed.
- Performance investigation (`docs/strategies/performance-investigation-2026-10.md`, tools `algo-bot/tools/performance_investigation/`; no runtime
  change): AE signals do not beat random entries with the same stops (P(+1R first) 46.0% vs 49.5%, negative in every symbol and session; at their own
  technical geometry with market entries -0.028R vs random, CI -0.10..+0.05); stops are not hunted (70% of stopped trades reach 1R later vs 67% for
  random); the replay agrees with production on 88.5% of the same opportunities; and a zero-edge system is unstable because lots depend on equity only
  (XAU about 5% of the account per trade), 4.85 groups are open on average (up to 11) and same-USD-direction FX trades correlate at +0.35.
- Box Breakout (`box_breakout`) is removed from the system, as Snap-Back, Momentum Ride, the Breakout Retest Scalp and Range Sweep were: deleted, not
  disabled. Gone: the Go package and its registry, stop-envelope, MAD (`breakout_retest` affinity), legacy-detector and technique-zone-source entries,
  the `analysis.yml` block and the `selection.box_breakout_enabled` switch (the `selection` block is empty and removed), the Python catalog row, name,
  scope profile and provenance entry, the legacy-parity pairing and generator, its 36 decisions in `legacy-strategies-oracle.json`, the spec page and
  fixtures. The catalog is now 16 strategies; Break & Retest is the only breakout strategy. Kept: ledger rows, dated audits and results (rows deleted only
  from `ae-quality-replay-results.json` and `ae-strategy-matrix.yml`), the production exposure fixture, the shared `analysis.breakout.*` regime thresholds
  (still read by the detector-contract frame) and the retired `Breakout Continuation` profile, which now reads the Break & Retest switch. Tests that used
  Box Breakout as a generic strategy now use Break & Retest (same market-route profile). Needs analysis-engine and algo-bot deploys; no open plan names
  the strategy as a scalp, so the executor is unchanged.
- Snap-Back, Momentum Ride and the Breakout Retest Scalp (`scalp_breakout_retest`) are removed from the system, as Range Sweep was: a removed
  strategy is deleted, not disabled. Gone: the three Go packages, their registry, stop-envelope, MAD, instrument-policy and scalp-book entries,
  their `config/analysis.yml` blocks and the `selection.momentum_ride_enabled` / `snap_back_enabled` switches and `scalping.breakout.*`
  leaves; the Python catalog rows, display names, scope profiles, taxonomy flag and Breakout Retest V2 constants; the executor's scalp-name entry;
  their specs, parity oracle decisions (`detector-parity-oracle.json` keeps break_retest, range_edge and fade_scalp), `test/scalpparity`, the
  scalp and impulse oracle JSON and generators. The catalog is now 17 strategies and the only M1 scalp is Impulse Pullback. Reason: no measurable edge over random entries (production, 29 Sep-15 Oct: Breakout Retest Scalp 10 trades, Snap-Back 1, Momentum Ride 0; replay 17 / 45 / 29 setups). Kept on purpose: ledger rows, the
  dated audit documents and results JSON (their rows for these strategies are deleted only from `ae-quality-replay-results.json` and
  `ae-strategy-matrix.yml`), the production exposure-group fixture, and the `Breakout Continuation` legacy profile (retired name; it now reads
  the Box Breakout switch because its old switch is gone). Needs an analysis-engine, algo-bot and executor deploy. The executor no longer
  names "Breakout Retest Scalp" as a scalp, so deploy it when no plan of that strategy is open.
- AE analysis ground-truth check (`docs/strategies/ae-ground-truth.md`, tool `algo-bot/tools/ae_ground_truth.py`, Go dump test
  `analysis-engine/test/groundtruth`; no runtime change): the engine's swings, breaks, FVG and supply/demand zones scored against an
  independent definition-based labelling of 192 checkpoints of the five newest captures, plus 3 hand-marked windows (same author as the
  tool, not an independent human check). Swings, breaks and FVG are correct by the definitions; micro swings (32-48% reverse 3 ATR) and sub-0.2 ATR
  FVG zones (29-39% of live) are noise; supply/demand zones react 2.1x an arbitrary candle, recall by origin time 67% (H1).
- AE quality calibration (`docs/strategies/ae-quality-calibration.md`, tool `algo-bot/tools/ae_quality_calibration.py`; no runtime change):
  97 measured features of 5,803 filled replay observations tested chronologically (development before 7 Oct, out of sample after) with a
  Bonferroni rule. None is supported once the instrument is controlled; the existing quality is inverted (high tercile -0.124R / -0.188R
  dev / OOS vs low +0.004R / -0.069R). No rebuilt formula is shipped because there is no component to calibrate it on.
- Arbitration no longer reads any quality score: `actionability.scanner_gates.quality_ranking: false` (`config/auto-algo.yml`) orders
  executable intents by freshest confirmation then id, and a BUY/SELL conflict is held unless exactly one side agrees with the
  higher-timeframe bias (the 0.15 quality margin is not consulted). `analysis.arbitration.quality_ranking: false` does the same for
  the Go arbitration telemetry. The offline impact report (`docs/strategies/arbitration-impact-report.md`, 15,064 cycles over every committed
  production capture) finds no relation between `quality.overall`, stars or `v2_raw` and hypothetical outcome (Spearman -0.03 to -0.05;
  the 3-star / quality 1.0 bin averages -0.09R against +0.01R) and no measurable difference in outcome between the two orders
  (+0.001R, 95% CI -0.04..+0.04). Cost: 109 more held conflict cycles (176 vs 67 of 1,435); the 325 conflicts a quality gap used to settle
  against the bias or without one are now held or follow the bias. Rollback: set `quality_ranking: true`. Needs an algo-bot and an
  analysis-engine deploy (the Go change only relabels `go_thesis_id` and the telemetry).
- XAU never stacks either: the XAU pack gets `exposure.same_direction.max_groups: 1` (`config/instruments.yml`), the rule FX got in #784.
  A new autonomous XAU group is admitted only if no XAU group is pending, submitted, partially open or open in its direction,
  whatever the strategy and whether or not it is a scalp; a scale-in ladder is one group and still scales in. The legacy XAU rule
  (stack after TP2, scalps freely) no longer applies. Evidence: 13 of 156 filled XAU groups (29 Sep-14 Oct) entered on an open
  same-direction group, up to four at once on 12 Oct, and averaged -0.39R against -0.09R alone (small sample). Opposite-direction
  rule (150 pips) unchanged. Needs an algo-bot deploy; no executor, sizing or risk change.
- FX never stacks: every FX pair (EURUSD, GBPUSD, GBPJPY, USDJPY) is bounded to one same-direction group at a time
  (`exposure.same_direction.max_groups: 1` in both FX packs of `config/instruments.yml`, using the exposure policy merged in #774):
  a new autonomous group is admitted only if no group of that pair is pending, submitted, partially open or open in its direction,
  whatever the strategy and whether or not it is a scalp, and a group still counts after TP1 or breakeven. Stacking had continued
  after the Range Edge v3 change (13 of 44 trades from 13 Oct 11:54 entered on top of an open same-direction group, 12 of them Range
  Edge Scalp). Unknown exposure (a stale executor snapshot) retains the setup instead of trading. XAU is unchanged; manual /algo plans
  are never refused. The unapplied USDJPY patch is removed. Needs an algo-bot deploy; no executor, sizing or risk change.
- Supply and Demand v3: a confirmed reaction on a zone already touched more than `maximum_zone_touches` (new optional parameter, 2 in
  `config/analysis.yml`; default 0 = unlimited, the frozen publishers' behavior) no longer publishes. Zones touched 3+ times were the worst slice on both
  sides in both replay halves (Supply -0.06R / -0.21R, Demand -0.31R / -0.39R). Hypothetical mean: Supply -0.01R to +0.03R, Demand -0.18R to -0.17R, so Demand
  remains negative and is not fixed by this. About 5% fewer candidates; opportunity IDs change with the version. Target geometry and `Quality.Overall` unchanged.
  Frozen replay baselines regenerated.

### Changed
- Trendline v4 (`docs/strategies/trendline.md`): the target is the nearest opposing liquidity at least `minimum_target_distance_atr` (1.0, new
  parameter) from the entry; with none nothing is published. v3 reported twice the distance from the entry to the interaction band
  edge, unrelated to the published stop (median room cover 0.05, technical RR below 1 in every replayed setup); v4 measures median
  technical RR 3.4 and room cover 0.84. Opportunity IDs change with the version; `Quality.Overall` is unchanged. `trendline_reaction` is now
  measured-only in the legacy parity test (7 of the oracle's 8 decisions).
- No observe-only (owner rule 2026-10-14): `observe_only_strategies` and `observe_only_structure_timeframes` are empty on every instrument.
  **This turns on live trading** of `impulse_pullback` (every instrument it is configured for: XAU), `liquidity_sweep` (XAU) and the M15
  supply/demand zones (all instruments), none of which traded before. The containment mechanism stays in code, dormant. The optional Confluence
  Zone XAU containment patch and its test were removed.

### Changed
- Range Sweep Scalp removed (owner-approved 2026-10-14; a retired strategy is removed, not disabled). The Go package and
  registry entry, `config/analysis.yml` entry and the scalp-book leaves only it read (`range_buy_maximum_position`,
  `range_sell_minimum_position`, `trigger_maximum_age_bars`), the Python catalog id/scope/name/profile, the executor scalp-name
  list, its spec, parity oracles and tests are gone; the catalog is 20 strategies. Closed XAU trades keep their ledger rows. Close any
  open Range Sweep plan before deploying: the executor manages a plan by its strategy name. Evidence: docs/strategies/ae-quality-certification.md.

### Fixed
- Executor `realized_pips` (`volume_weighted_pips`) now includes the stop-out loss. The broker-absent close handler zeroed a
  vanished leg's `RemainingVolume` before valuing it, and `VolumeWeightedPips` skips legs without volume, so every full stop was
  recorded as 0.0 pips and a runner stopped after TP1 kept only its booked pips (`LegsAsTheyHeldVolumeAtClose`). Rows already in
  `auto_trade_results` are not rewritten: until a row's close date is after the deploy, count a `full_stop` as -1R
  (docs/strategies/ae-quality-certification.md).

### Added
- AE quality audit of all 21 strategies (`docs/strategies/ae-quality-certification.md`,
  `ae-strategy-retirement-review.md`, `ae-quality-replay-results.json`, `ae-strategy-matrix.yml`): technical, execution,
  performance and evidence verdicts, quality-score math, replay and production R. Proposals only: no enablement, containment,
  stop, target or size changes (two config patches are prepared, not applied). Adds the all-strategy causal replay and
  invariant test (`analysis-engine/test/aequality`), the aggregation tool (`algo-bot/tools/ae_quality_eval.py`) and five
  closed-bar captures. Reports that `realized_pips` excludes the stop-out loss of full stops (executor
  `volume_weighted_pips`), so a full stop is counted as -1R in the audit; not fixed here.

### Changed
- Range Edge Scalp v3 (`docs/strategies/range_edge.md`): the edge a fade trades must still be a range edge. The scalp
  structure builder now keeps the barriers it discards because price accepted through them (`ScalpStructure.Broken`;
  the barriers and range are unchanged), and Range Edge refuses a fade of an edge at or beyond an outermost broken edge of its
  side unless price reclaimed it (`reclaim_closes`) or a new range formed after the break, refuses while price is still beyond
  the edge or pressing it (`pressure_bars`, `pressure_minimum_rise_atr`, `rejection_close_strength`), requires the confirming candle to close back inside,
  fails closed on a gap in the reaction window, and names a range re-established after a break by that break (`range:<side>:break:<time>`; not stable across
  window slides, documented). Stops the 12 Oct USDJPY staircase (three of its five admitted SELLs) at the source.
  New required parameters in `config/analysis.yml`; opportunity IDs change with the version; `Quality.Overall` and the
  candidate contract are unchanged (three measured quality components added). `range_edge` left the Python parity oracle (its
  v2 decisions are reproduced by replay in the certification that follows); the Confluence Zone replay certification no
  longer counts Range Edge among "the other strategies" and its other-strategies baseline excludes it. **Not deployed.**
- Confluence Zone (`confluence_zone`) is rebuilt as v3 (`docs/strategies/confluence_zone.md`,
  `docs/strategies/confluence-zone-v3-technical-spec.md`), replacing the Python-parity v2 whose forensic audit
  (`docs/strategies/confluence-zone-xau-forensic-audit.md`) found that `minimum_facts = 2` counted labels, the entry
  was the union of the members, a member could be created by the reacting candle, two quality factors were
  constants and the target could be an invented 2R. v3 requires `minimum_facts` **independent** sources (structures
  cut from one displacement, gap or inversion are one), trades the region they actually overlap, admits only
  structures confirmable before the touch candle opened, confirms from measured candle facts (never colour), reports
  only measured quality factors, sets the stop beyond the supporting structures' full extent and the reaction's
  adverse extreme and **refuses** (never tightens) one over the instrument's execution cap, and publishes no target
  unless real, unswept opposing liquidity with room exists (reward:risk is judged against the stop the execution layer
  will use). Structures that share a source candle are one source. New required parameters in `config/analysis.yml`;
  `execution_stop_max_pips` and `execution_stop_min_pips` are injected per instrument. The strategy reads the zone
  chain's structures as facts independent of where price is now and as they stood before the touch candle
  (`LegacyFrame.StructuralInstancesAsOf`: the same instances without the retest-proximity test, judged on the earlier
  candles; the frozen publishers' `Techniques` are unchanged). `Quality.Overall` keeps its scale (stars out of three) and no arbitration, risk, sizing, ladder,
  exposure or enablement setting changes. Opportunity IDs change with the version, and an opportunity is the side and the confirming candle (one confirmation is one opportunity, whichever touch or supporting set it is seen through). **Not deployed.**

### Added
- Same-direction group and cumulative-risk exposure policy, instrument-owned and atomic (`algo-bot/app/autotrade/group_exposure.py`,
  `exposure.same_direction` in `config/instruments.yml`, `docs/risk/same-direction-exposure-incident.md`). Reproduces the
  2026-10-12 USDJPY incident (four Range Edge Scalp SELLs admitted between 06:05 and 09:01 UTC against one rising resistance:
  the 45-minute entry-corridor clock lapsed by 57 s and 2 s while the earlier plans were still open, and scalps may stack with no
  count). With the policy declared, a group is admitted only if the symbol's pending, submitted and open groups plus the new
  one fit `max_groups`, the direction and symbol money budgets (lots x distance to the current stop x pip value, shrinking with
  bookings and stop moves) and the same-thesis rule; unknown exposure fails closed; admission is one Lua script per symbol and
  direction with release on failure, supersession by the executor runtime and a TTL. **No instrument declares the policy in the
  committed config, so live behaviour is unchanged**; the proposed USDJPY `max_groups: 1` is an unapplied patch for owner
  review (`docs/risk/same-direction-exposure-usdjpy.patch`). Adds `lupa` to the dev requirements (the script tests run on fakeredis).
- Range Edge v3 replay certification (`analysis-engine/test/rereplay`, `docs/strategies/range-edge-v3-certification.md`,
  `range-edge-v3-replay-results.json`): test harness, the v2 baseline of what master published on the six committed production
  captures, and generated evidence only; no behaviour change. Reproduces the 12 Oct USDJPY opportunities id for id, shows v3 refusing
  the continuation of the accepted break (and one winner), shows no demonstrated change in expectancy, asserts every other
  strategy's candidates equal master's, and records two adversarial review passes per PR with what was fixed and what is only
  stated. Includes the deployment and rollback preparation for the same-direction exposure policy and Range Edge v3. **Not deployed.**
- Confluence Zone v3, part C: replay certification (`analysis-engine/test/czreplay`, `docs/strategies/confluence-zone-v3-certification.md`,
  `-replay-results.json`, `-sensitivity.json`). Test harness, committed production captures and generated evidence only: no strategy,
  config, sizing, arbitration or enablement behaviour changes. It replays XAU and four FX pairs through the engine path with four models (legacy
  intersection, frozen v2 union, v3 structure with v2 confirmation, full v3) with causal hypothetical fills, asserts that v2 reproduces the
  production trades, that the other strategies' candidates equal master's, and that one confirmation is one opportunity. Result: no
  demonstrated positive expectancy for v2 or v3 on XAU (v3 hypothetically negative); an optional, **unapplied** XAU containment patch is
  `docs/strategies/confluence-zone-v3-xau-containment.patch`. `replaycapture.Options.StrategyParameters` lets a replay override a strategy's
  parameters. **Not deployed.**
- Confluence Zone v3, part A: the structural confluence engine (`analysis-engine/internal/structuralconfluence`,
  `docs/strategies/confluence-zone-v3-technical-spec.md`). A pure library, **not yet wired into any strategy, so
  no live behaviour changes**: it derives a provenance-carrying fact (displacement leg, structure break, gap,
  inversion) and a closed-candle availability time for every supply/demand, order-block, FVG and iFVG instance;
  groups facts that are one underlying event (transitively); and finds, by an exact interval sweep, the regions
  every price of which is supported by at least `minimum_facts` independent groups at a given instant, with a
  stable episode identity that does not depend on input order. `techniquezone.provenance.go` exposes the
  matching rules of the zone chain's own constructors. New committed real capture
  `replay-xau-production-capture-20261013.json`.

### Changed
- XAU now executes `ifvg` (v3) and `session_level` (v4): both names are removed from
  `instruments.XAU.overrides.execution.go_opportunity.observe_only_strategies` (owner's decision, 13 Oct 2026;
  `liquidity_sweep`, `impulse_pullback` and the M15 structure containment stay). The hypothetical XAU replay is
  not evidence of an edge (iFVG about zero, Session Level negative: `docs/strategies/xau-enablement-2026-10.md`).
  Rollback: restore the two names; it stops new plans only. No sizing, risk or exposure change.

### Added
- XAU enablement review for `ifvg` (v3) and `session_level` (v4) (`docs/strategies/xau-enablement-2026-10.md`):
  the certification checklist, an out-of-sample XAU replay of both strategies (new capture
  `replay-xau-production-capture-20261012.json`), the safety and rollback verification
  (`algo-bot/tests/test_xau_enablement_chain.py`: with the proposed list simulated, both reach a valid
  TradePlan V8, a candidate without a confirmed reaction cannot execute, the other XAU containment and FX are
  unchanged, and restoring the two names re-contains new matches without cancelling or altering a published
  plan) and the applyable patch that removes the two names from XAU's `observe_only_strategies`. **The patch is
  NOT applied: `config/instruments.yml` is unchanged and XAU execution of both strategies stays contained until
  the owner decides.** `session_level`'s XAU replay leans negative (14 filled setups, mean -0.64 R) and
  `ifvg`'s is indistinguishable from zero (24 filled, -0.04 R); neither is evidence of an edge.

### Changed
- Session Level (`session_level`) is rebuilt as an independent Go contract (v4, `docs/strategies/session_level.md`).
  It builds its own levels from the candles of a period that has COMPLETED and really covers it (Asia, London, New
  York from M5; the previous trading day and week from H1, with the 21:00 UTC rollover), refuses a period with a
  hole, a missing start or end or too little coverage, never replaces an incomplete newer occurrence with an
  older one, and judges two reaction models inside the one strategy: a qualified first-touch rejection (a fresh
  approach, a touch within tolerance, a rejection candle that closes back above the level inside a bounded window)
  and a liquidity sweep and reclaim (a sweep after the level became available, reclaimed by the rejection candle
  within 6 candles; two closes beyond the breakout buffer are an accepted break, not a reversal). The touch count
  is counted from the candles (the hard-coded 2 is gone; none is claimed when the history cannot show it), the
  stop sits beyond the level and the reaction's whole extreme (the sweep wick included) and is refused, never
  tightened, over the instrument cap, and the target is the nearest credible opposing swing or unreached level.
  Measured components are published and `Quality.Overall` stays on the stars/3 scale. Expiry 24 h -> 4 h.
  **Session Level trades on FX, so this changes live FX behaviour** (164 setups on the four FX captures become
  27, with no proven change in expectancy); XAU stays observe-only, and its hypothetical XAU replay leans
  negative. `test/slreplay` reproduces the v3 weaknesses on the real captures with an independent audit and
  replays the five losing XAU trades; a new `replay-xau-production-capture-20261012.json` (read-only from
  production) adds an out-of-sample XAU window. The frozen Python detector in `test/legacyparity` is now
  measured only. Regenerates the XAU replay meta.

### Changed
- iFVG is rebuilt as an independent Go contract (v3, `docs/strategies/ifvg.md`). It owns its fair-value
  gap (three consecutive closed M5 candles, a displacement candle between them, at least 0.5 ATR wide),
  accepts an inversion only on a candle that CLOSES through the gap by a buffer with a measured body,
  close location and displacement (a wick or a hairline close is not an inversion), requires a fresh retest
  strictly after the inversion and a rejection candle that closes back on the new side, and puts the stop
  beyond the gap's far bound and the retest extreme (refused, never tightened, over the instrument cap). The
  resting observation, the canonical zone strength and the fabricated quality components are gone; measured
  components are published and `Quality.Overall` stays on the stars/3 scale. Expiry 24 h -> 4 h. **iFVG trades
  on FX, so this changes live FX behaviour** (764 confirmed setups on the four FX captures become 49, with no
  proven change in expectancy); XAU stays observe-only. `test/ifvgreplay` reproduces the v2 weaknesses on the
  real captures. Replaces the v2 fixtures in `test/strategy`; regenerates the XAU replay meta.

### Changed
- CRT (`crt`) is rebuilt as v3: a fully closed H1 candle is the range, an M5 candle sweeps an edge by a
  real threshold, an M5 close reclaims it, and an M5 structure shift (a close beyond the last confirmable
  swing, with measured displacement) confirms it. The stop is placed beyond the actual manipulation
  extreme and is never tightened: if that honest risk exceeds the instrument's execution stop cap the
  setup is refused with an explicit reason (`risk_exceeds_execution_envelope`). The objective stays the
  opposite H1 edge. Replaces the frozen Python-parity v2, which indexed M5 candles with an H1 position
  (the same M5 episode read differently with 20 or 400 H1 candles loaded), accepted a one-tick pierce,
  and put the stop inside the sweep wick in 105 of 127 replayed setups. Everything is read from closed
  candles and related across timeframes by time; ATR is Wilder ATR(14) over a fixed trailing window so
  no result depends on how much history is loaded. Candidate identity (`technique:crt:<side>:<anchor>`)
  and the Algo Bot CRT scope contract (confirmed reaction, `h1_impulse_range` /
  `m5_range_sweep_reclaim` evidence, confluence floor) are unchanged. Replay of the committed captures:
  127 v2 setups, 1 published v3 setup (XAU 21 Sep SELL): v3 is far more selective by construction. See
  `docs/strategies/crt.md` for the specification, the evidence and the unresolved risks. The analysis
  engine needs a restart; no executor change.

### Fixed
- Gold fixed-R targets are priced from the stop and entry the card prints. The card-price snap (#759) moved
  the stop away from the entry and rounded the legs, but a fixed-R plan kept TP1-TP4 priced from the
  pre-snap risk, so a 60 pip stop carried targets spaced 52.4 pips: production 2026-10-09 08:51 Key Level
  SELL read TP1 0.86R ... TP4 3.48R on a card that says 1R-4R (04:45 BUY: 0.78R ... 3.28R). The snap now
  re-prices the declared R multiples from the snapped entry and stop, whole-number prices as before, and
  keeps Go's exact prices when the ladder would collapse. Affects only plans whose stop or legs the snap
  moved; two production plans since the #759 deploy.
- The executor no longer opens a new entry on a stale quote. `SpotPrice` carries the broker tick time
  (the field Python's 5 s spot rule reads), but `TradePlanRuntime` evaluated whatever tick it saw last,
  and the last tick survives a feed stall or reconnect. `AutoTradeOptions.MaximumQuoteAgeSeconds`
  (derived from `analysis.spot.maximum_age_seconds`, at least 15 s; no new config key) now defers entry
  evaluation until a fresh tick; reconciliation, management of open positions, cancel intents, resting
  orders and broker stops are unchanged. P3 execution audit: `docs/strategies/execution-audit-p3.md`,
  reproducible with `algo-bot/tools/execution_audit.py` (read-only). New BUY/SELL mirror and plan
  invariant tests cover 20 gold strategies. Needs an executor restart to take effect.
- Go scalps are sized as scalps. The plan builder recognised a scalp plan only by family `scalp` or mode
  `scalp_m1`, which none of the five Go scalps carry (family `range_reversion`, mode `go_m5_*`), so they
  got the structural `risk_percent` 1.0 and could never take the configured scalp sizing mode. It now uses
  the strategy taxonomy. Lots are unchanged under the current `equity_table` sizing. Audit:
  `docs/strategies/scalp-sizing-and-enablement-audit.md` (unenforced `max_group_risk_percent`, shared
  `scalping.mode` and `technique.sd.enabled` switches).
- P1 finalization (no production ranking, risk, containment, enablement or geometry change). A Go
  invalidation or expiry keeps its strategy, direction and `go_<reason>` attribution on the route
  outcome and on the setup record (new optional fields, old records still load); a redelivered
  terminal event retries a failed projection; an executor or broker outcome is never overwritten by
  an analysis-terminal stage; startup reconciliation keeps the recorded Go reason instead of
  `startup_reconciliation`.
- `tools/arbitration_eval.py` (offline only) takes eligibility from the production registry and
  admission code instead of parsing source (supply/demand were wrongly treated as tradable), the
  simulator is strictly causal (open positions at the end of data are censored, not settled at the
  last close), and the reproduction claim is split into function, pipeline and historical-decision
  equivalence with explicit denominators. The corrected result replaces
  `docs/strategies/arbitration-eval-results.json`; the earlier one is kept as `.p1-initial.json`.
  Keep Model A: no alternative ranking has independent evidence.

- Range Edge Scalp (and Fade Scalp) on XAU no longer takes gold's 50-70 pip structural stop envelope.
  Production 2026-10-09: a Range Edge Scalp SELL had Go's invalidation 23 pips from the entry, but the
  Go stop envelope attached to every non-M1 strategy was the instrument's 50-70 band, so the stop was
  widened to 50 pips (`go_invalidation_widened`) and the trade lost 50 pips; the same happened at
  2026-10-08 12:25 (-50). The XAU instrument now declares `stop_envelope.scalp_min_pips: 15` /
  `scalp_max_pips: 45` (the range-room floor and the scalping book's cap), and the Analysis Engine
  uses it for the range-room strategies (Range Edge, Fade Scalp) only; every other strategy, and FX
  (which declares none), keeps its envelope. Needs an Analysis Engine and Algo Bot restart to take effect.
- A range scalp on XAU (Range Edge, Fade Scalp) books 1R and 2R (50/50, or 1R alone when the room
  allows no more), not gold's 1R-4R structural ladder, and takes no trail. FX already ran 1R/2R and
  is unchanged; structural gold strategies keep the 4R ladder.
- A scalp's plan no longer carries the XAU risk leg: the leg rests 15 pips inside a 50-70 pip gold stop,
  so on a 15-45 pip scalp stop it sat at or near the entry and added size. Applies to the two-leg
  Range Edge and Fade Scalp plans; the M1 scalps are single-leg and were unaffected. A new walk over
  all five scalps (Range Edge, Fade Scalp, Range Sweep, Impulse Pullback, Breakout Retest) pins their
  gold stop envelope (<= 45), target ladder (<= 2R), no trail, no band expansion and no risk leg
  (`tests/test_scalp_strategies_contract.py`, `stop_envelope_scalp_test.go`).

### Changed
- CI gates the bot starting, not its business logic. `Autotrade Integrity` now runs: Python - the
  9 startup and contract files in `algo-bot/tests/ci_autotrade_paths.txt` (every module imports, the
  entrypoint boots, the Go-only startup gate, startup reconciliation, env/channel config, logging,
  supervised loops, the TradePlan V8 contract, Go analysis event parsing); C# - build plus broker
  authorization, token lifecycle, health and the V8 contract; Go - build, vet, the production config
  resolving with all 21 strategies wired, engine bootstrap, logging and the Kafka event schemas.
  Strategy, parity, card, pips, arbitration and execution-policy tests are no longer run in CI, so a
  new implementation cannot turn the checks red by changing a number. The test files themselves are
  still in the tree.

### Changed
- Gold zone strategies trade a 30-50 pip entry band, and the XAU stop may reach 70 pips (owner
  2026-10-09: "60 as well, even 70, we are making profit by the RR"). Every XAU zone strategy (Key
  Level, Supply, Demand, Order Block, FVG, iFVG, CRT, Confluence Zone, Flip Zone, Session Level,
  Trendline, Break & Retest; not the M1 or range scalps, FX or the market strategies) has Go's zone
  widened toward the stop to 30 pips when thinner, or trimmed to its 50 pips nearest the near edge when
  wider, with the shallow leg at the near edge and the deep leg at the band midpoint, as before. When
  a band is widened Go's invalidation follows it out by the same distance (so a 20 pip zone with a
  50 pip stop becomes a 30 pip zone with a 60 pip stop); when it is trimmed the stop stays where Go
  put it, so trimming never shrinks the risk. A zone whose stop lies more than 70 pips from the near
  edge is still rejected. `instruments.yml` XAU `stop_envelope.max_pips` 60 -> 70 (also the Go stop
  envelope cap; the Go replay golden changes only in `stop_envelope.cap_pips`). The root card prints
  the band the plan holds.

### Fixed
- Gold zone plans are placed on the numbers their card prints. Production 2026-10-09, Key Level BUY:
  the card read `Entry Zone 4,143 - 4,147` and `SL 4,141 · risk 56 pips` (4,147 to 4,141 reads as 60),
  while the plan held legs 4147.06 / 4145.11, a 4141.46 stop and a 4152.66 first target - the card
  rounds to whole numbers, the orders did not. For XAU zone plans (not the M1 and range scalps, whose
  15-20 pip stops cannot absorb a whole-number round) the planner now rounds the entry band, every
  ladder leg, the stop and the targets the way the card rounds them, and the executor places exactly
  them: legs 4147 / 4145, stop 4141 (60 pips, the cap), targets 4153 / 4159 / 4165 / 4171, risk leg
  4142.5. The stop rounds away from the entry whenever that stays inside the stop envelope (Go's
  floor/cap and the 60 pip reaction cap), otherwise toward it; a ladder that was whole R multiples stays
  whole R multiples of the new risk. Nothing is rounded when it would collapse two legs, break their
  order or leave the envelope: the plan then keeps Go's exact prices. FX is unchanged.

### Changed
- The Auto Algo root card no longer prints the "Risk leg" line added with the planner-declared
  risk leg. The plan still declares the leg (`entry.risk_leg`) and the executor places it
  unchanged; only the card text changes. Cards already published keep the line they have.

### Fixed
- Arbitration and publication correctness (P1 audit, `docs/strategies/arbitration-quality-audit.md`).
  A Go invalidation or expiry now records its own `go_<reason>` route outcome; before, the
  outcome stayed at its last waiting state and the next restart rewrote it to a generic
  `startup_reconciliation` (4,705 of 6,499 outcomes in four production days). Ranking treats
  a missing or non-finite score as unavailable, so the winner can no longer depend on delivery
  order (one NaN among four intents gave 8 results in 24 orders). A retained
  `required_limit_side_unavailable` state falls back to the next ranked intent instead of
  blocking it. Production ranking, risk, containment and exposure are unchanged: none of the
  alternative ranking models tested (per-strategy percentile, confluence-first) beat the
  incumbent on identical eligible sets, and outcome-calibrated ranking has too little clean
  broker data (19 trades with `realized_pips`).

### Added
- `algo-bot/tools/arbitration_eval.py` and `analysis-engine/test/replaycapture/dump_candidates_test.go`:
  a deterministic offline replay that compares ranking models on identical eligible sets,
  with the production 45-minute reservation, chronological dev / out-of-sample split and a
  conservative hypothetical-outcome simulator (not broker P&L).

### Fixed
- XAU Break & Retest is a Manual-style ladder. Production 2026-10-08: a retest band of
  0.23 (4114.91-4115.14) was one market_watch order, risk 47 pips, and the card printed
  "Entry Zone 4,115 - 4,115". Its band is a level (median 0.26 on XAU), so it never
  qualified for the zone ladder. XAU now widens the entry band to 50 pips toward the stop
  (the FVG's execution-band rule), rests 80% at the near edge and 20% at the band's
  midpoint, and the stop follows the band inside the 50-60 pip envelope (held to the 60 pip
  cap from the near edge). Incident numbers: band 4110.14-4115.14, legs 4115.14 / 4112.64,
  stop 4109.14 (60 pips). FX keeps its single entry. The Auto card of a limit-ladder plan
  prints its real resting prices (a single price as "Entry Price", never "4,115 - 4,115").
- The card price is now the order price. Production 2026-10-08 (XAU) placed two
  orders away from their cards: Range Edge SELL, card 4,125-4,127, ordered at 4124.19
  (the scalp momentum chase took the quote 6 pips past the zone) and stopped out in 8
  minutes; Key Level SELL, card 4,126-4,130, held a third RISK leg the executor had
  injected itself (0.05 lot at 4130.01) that neither the plan nor the card showed, so
  real risk was 37.6 pips instead of 59. Range Edge now enters only with the quote
  inside its card zone (like Breakout Retest) and otherwise waits for a retest. The
  planner declares the XAU risk leg in the TradePlan (`entry.risk_leg`: price and
  lots, from `execution.reaction_risk_leg`, equity from the executor snapshot, the
  smaller tier when unknown), the card prints a "Risk leg" line, and the executor
  places exactly the declared legs: the injection and `ReactionRiskLegEnabled` are
  gone. Manual `/algo` ladders declare the same leg. Plans without `entry.risk_leg`
  place none.
  **Deploy order:** deploy algo-bot first, then ctrader-engine; an old executor given
  a plan with `entry.risk_leg` ignores the field and keeps injecting its own leg, and
  a new executor given an old plan places none.

### Changed
- Auto Algo now measures R the way Manual Algo does. The executor publishes `risk_pips` on
  target and close events: the distance from the group's fill to the ORIGINAL stop, never the
  RISK leg (which rests close to the stop and would inflate R; it still counts in the pips of
  an archived target). When a target was archived it is the deepest non-RISK fill; for a full
  stop with no target it is the weighted non-RISK fill, so a clean stop-out reads -1R. The
  close line prints that R (`+85 pips · +2.4R`) and the journal's `r_multiple` uses it
  (`auto_trade_results.risk_pips`, NULL for older rows, which keep the previous volume-weighted
  stop distance). Until now the V8 executor never sent a stop distance, so auto close lines
  carried no R. Pips, `result_pips` and cards' pips are unchanged.
- Loss lines no longer print a doubled minus (`losing -47 pips` is now `losing 47 pips`), on
  both the auto close line and the Manual Algo close card.

### Changed
- Strategy independence: no strategy family. A Confluence Zone overlap no longer removes a
  technique's candidate (`TechniqueSource.Technique` reads only the technique's own
  instances), so FVG, Order Block, Supply, Demand, iFVG and CRT publish their own setups
  even where a band covers them. This is a deliberate departure from the frozen Python
  oracle, whose golden is unchanged and still proven through
  `TechniqueExcludingConfluenceCoverage`. Measured on the XAU M1 production capture (Oct 2-6): +124 opportunities
  (1,663 to 1,787; `ifvg` +45, `order_block` +26, `demand` +25, `fvg` +13, `crt` +10,
  `supply` +5; nine published supply/demand opportunities now carry a different instance of the same technique). Exposure is unchanged by design: same-thesis arbitration and the
  45-minute / 1-ATR entry corridor still admit one trade per coinciding corridor, with
  every strategy's attribution preserved.
- Algo Bot: execution policy, tiering, entry-drift tolerance, confirmation contract and
  behavior flags are now one explicit row per strategy (`strategy_catalog.py`) instead of
  nine family policies; `strategy_registry.py` and the family fields of `strategy_names.py`
  are gone. Output for 60 strategy names and aliases (policy values, 120 tier cases, drift
  cases, flags) is identical to the family-era code (`test_strategy_independence`). The
  telemetry key `policy_family` is now `policy_strategy`. The Go stop envelope and the
  executor's `IsScalpPlan` likewise decide per strategy. `strategy_family` remains on
  TradePlan V8 and persisted events as a record label only. Full list:
  `docs/strategies/independence-audit.md`.

### Fixed
- The executor now reports the trade's true result. `position_closed` carries a new
  `volume_weighted_pips` (pips already booked at target closes plus each leg's still-open
  volume at its exit, over the whole filled volume) and the journal stores it as
  `auto_trade_results.realized_pips`. Until now only the highest target reached was
  recorded (`result_pips`, owner directive, unchanged), so a trade that booked TP1 on half
  the volume and then stopped the runner at break-even was journaled at TP1's full pips and
  no realized figure existed anywhere. `group_realized_pips`, `target_pips`, `result_pips`
  and the cards are untouched; older rows have `realized_pips` NULL.

### Security
- Execution containment is now enforced at plan admission as well as at match
  creation (`go_containment.py`), so a match stored before a containment change can
  no longer become a TradePlan. Verified against production first: the deployed
  build is `31b8e57` with a config identical to master, and every XAU fill of
  `ifvg`, `liquidity_sweep` (last 5 Oct), `session_level` (6 Oct) and
  `impulse_pullback` (7 Oct) predates the build that contained it (4a309b3 at
  09:34 UTC 6 Oct; 943707a at 07:06 UTC 7 Oct); no contained strategy has filled since.
- The M15 supply/demand extension is analysis-only: `observe_only_structure_timeframes: [M15]`
  on every instrument, driven by a typed `structure_timeframe` field on
  `analysis.opportunity.v1` instead of the `htf_zone_m15` evidence string (still read
  as a fallback for events published by the previous engine during a rolling deploy).
  Ordinary M5 supply/demand is unaffected.

### Added
- Supply and Demand also trade confirmed reactions at M15 zones. Until now the
  technique publishers (frozen Python contract) read the M5 zone population only,
  so a fresh M15 supply such as XAU 4109-4118 could never produce a sell setup.
  `analysis.strategies.supply|demand.higher_timeframes: [M15]` makes the engine also
  evaluate the M15 frame's own supply/demand zones against the M5 closed bars (same
  reaction, entry and stop rules; separate candidate `technique:...@M15` with
  evidence `htf_zone_m15`; no M5 decision changes). Replay of the 7 Oct XAU capture:
  no envelope removed or changed, 108 added (63 supply, 45 demand). Remove the key to
  turn it off.

### Changed
- Manual `/algo` stop management is restored to its pre-V8 behavior (the V8
  migration had replaced it with BE+6 ticks per leg after TP1 and the TP1 price
  after TP2, which stopped runners out earlier). TP1 moves the whole ladder to
  one group-economic stop funded by the booked TP1 profit (below the remaining
  legs' VWAP, never loosening a held stop, never shallower than the deepest
  entry); TP2 moves it to the actual shallow entry; later targets trail one
  behind, two behind at the second-to-last rung. Autonomous plans are unchanged.
- Phase 2 — same-thesis arbitration. Opportunities on one symbol and direction that
  share a Go thesis group, a structural id or an ATR-padded entry corridor now
  compete in the decision cycle and exactly one publishes, best-first on
  execution eligibility, strategy quality, confluence, structural quality,
  freshness and intent id (no tier, source priority or strategy-class
  favouritism); the rest are suppressed as `same_thesis_suppressed`. The
  pre-arbitration merge that kept a primary by strategy class is gone. The
  45-minute entry-corridor reservation is one Redis script, so two workers cannot
  both win a corridor, and it fails closed when the script cannot run.
- Execution containment: `session_level` is observe-only on XAU (0 of 5 live
  trades won, -204 pips, all Asia) and `impulse_pullback` is observe-only on
  every instrument (net -49 pips over 11 live trades). Both stay analysed.
- Removed 158 config keys that nothing read, including the whole
  `execution.technique` kill-zone clock gate (every switch was off; session is
  context, never a gate), `multiple_matches_enabled`, `conflict_margin`,
  `use_quality_ranking` and the duplicated demo overrides. Removed ~9k lines of
  unreachable Python (ZoneWatch, range-context chain, mapped re-arm, scalp risk
  engine, withdraw-scope tool), unused Go helpers and four unused C# members,
  with the tests that only exercised them.
- Documentation rewritten to the final system (`docs/{architecture,execution,
  configuration,operations}.md`, `docs/strategies/`); migration, shadow, ZoneWatch
  and scalp-lane notes deleted.

### Fixed
- Manual Algo pips are measured from the group's DEEPEST fill again, the risk leg included
  (owner, manual 10, 2026-10-08: a SELL zone 4138-4141 with three filled legs showed TP1
  "+51" because it was measured from the first fill, 4138.01, instead of ~4141 for +80).
  V8 `tp_booked` events carry that figure as `target_pips`; the handler ignored it and fell
  back to the first-fill calculation. The terminal close now also takes the highest archived
  target's pips when the executor sends no group blend, so a stop-out of the runners (the
  risk leg included) after a hit target counts only the targets that were hit, never the
  stop. Realized R uses the deepest fill derived from the same event. A plain stop-out with
  no target is unchanged.
- Manual Algo: TP2 was never announced when the exit filled a fraction of a pip short of
  the target (manual 9, 2026-10-08: the event reported 99 realized pips, was read as the
  already-booked TP1 and silently dropped). The ordinal now comes from the executor's own
  `highest_booked_target_index`; realized pips are only the fallback for events without it.
- Manual Algo: after TP1 the group's stop goes to the zone's deep edge (SELL 4138-4141 -> 4141;
  owner 2026-10-08, manual 10 stopped at 4142.73 because the deepest non-risk LEG was only
  4139.5 and capped nothing), filled or not, the pre-V8 rule, instead of the funded-economic stop
  that landed at 4144.5 when only the shallow leg had filled (zone 4143-4146). The stop
  after TP2 stays the shallow entry. The funded-economic stop remains only as the fallback
  when no declared entry is known.
- MAD's sweep tolerance floor used the global FX pip size `0.0001` for every instrument; it
  now uses the instrument's own (XAU 0.1, JPY crosses 0.01), as the frozen classifier did.
  MAD is telemetry only (confluence scoring is v1) and every replay and parity golden is
  unchanged. The XAU loss attribution behind this change is in
  `docs/strategies/xau-loss-attribution-2026-10.md`: no Key Level or Range Edge rule is
  changed because no defect is demonstrated.
- Session Level, Flip Zone, Trendline and Box Breakout again publish the decision of
  the frozen Python detectors they replaced (`session_level_reaction`,
  `flip_demand/supply_zone_reaction`, `trendline_reaction` V2, `box_breakout`), only as
  confirmed reactions through the shared detector contract. Measured before the fix on
  the same bars, Go fired about six times as often as Python on Session Level (1,831
  confirmed bar-states against 316 decisions, 163 identical) and matched 2 of 91 Flip
  Zone decisions. `test/legacyparity` now replays five real captures against the
  oracle `1c9f323`: 316 session-level, 91 flip-zone, 8 trendline and 36 box-breakout
  decisions are identical in presence, direction, entry band and confluence stars, and
  Go is silent everywhere the oracle is. Their configuration changes: the unused
  `proximity_atr`, strength and box-geometry keys are gone and `breakout_accept_bars` /
  `breakout_max_age_bars` / the trendline chop gates are explicit.
- Impulse Pullback Scalp is ported from the Python scalp lane's
  `discover_impulse_pullback` (it was a simpler thesis): 4 ATR displacement and 0.5
  body dominance, corrective pullback, unmitigated M5 zone or key level with an agreeing
  closed-bar role, dealing-range location, M1 confirmation, structural stop and
  corridor target. XAU only. The real 33 h XAU capture holds no Python decision, so it is
  proven on seeded synthetic M1 captures only (labelled synthetic) and stays contained.
- The economic-calendar sync raised `AttributeError` on every attempt in
  production (the currency and oil keyword config became YAML lists while the
  parser split comma strings).
- A manual plan whose resting legs were cancelled directly in cTrader was
  re-sent `ProtoOACancelOrderReq` on every poll (13.5k attempts per leg in 24 h)
  and never retired. `ORDER_NOT_FOUND` is now terminal for the leg unless a
  broker position carries its client order id, which reconcile then adopts.
- Phase 1 — restored the XAU edge of the profitable week (14–18 Sep 2026).
  **Key Level** (`v3`) is now the Python detector of that week
  (`key_level_reaction` at `a1c77584`) on the detector-contract frame. Replayed
  over the same real bars, the previous Go Key Level reproduced the Python entry
  band on 1 of 638 XAU decisions, missed 194, fired 495 times where Python was
  silent and emitted several candidates on 24 % of bars. It now keeps ONE
  candidate per evaluation (highest confluence, nearest level on a tie), reacts
  off the wider proximal band, resolves ambiguous levels and opposing zones as
  Python did, and has no strength/proximity/target-room gate (none existed in
  the profitable system; the target is the nearest opposing liquidity, else a
  fixed 2R, and room remains the execution policy's call). Its structure is the
  profitable week's (`detector_contract: profit_week`: levels counted from swings
  only, order blocks caused by BOS only); the two 21 Sep Python changes moved 18 %
  of its decisions. Proven on 3310 Python decisions over six committed real captures (XAU of the
  profitable week and of the incident window, EURUSD, GBPUSD, GBPJPY, USDJPY) with
  0 mismatches (`test/keylevelparity`).
- **Breakout Retest Scalp** (`scalp_breakout_retest`, `v3`) is the Breakout Retest
  V2 engine that ran at the end of that week, replacing a 120-line box detector
  that had produced no trade since the migration: level sources (M5 structure
  flips, M5 key levels, equal highs/lows, compression box), the
  break → acceptance → retest → role-flip state machine, the five-component
  quality ranking with the best episode per direction, M1 execution confirmation
  of an M5 setup, and the structural stop and 1:2/1:1 corridor target. XAU only,
  evaluated on every closed M1 bar. Proven on 1939 real XAU M1 cycles (26
  opportunities, 0 mismatches, `test/scalpparity`) and 38 + 22 Python-generated
  unit cases. The Python adapter accepts the new evidence codes
  (`m5_breakout_level_*`, `m5_breakout_accepted`, `m5_breakout_retest_confirmed`,
  `m1_execution_confirmed`) with no Python recomputation.
- Supply, Demand, Order Block, FVG, iFVG, CRT and Confluence Zone now publish the
  frozen Python technique publishers' confirmed reaction instead of their own
  resting-zone judgement. The engine exposes the technique instances (scored
  unmerged zones, iFVG inversions, CRT ranges) on the execution frame, and
  `strategyutil.TechniqueSource` ports `_technique_reaction`, the confluence-band
  merge and `confluence_zone_reaction`. Proven bar by bar on 2,957 decisions over
  the XAU, EURUSD, GBPUSD, GBPJPY and USDJPY captures (`test/techniqueparity`,
  oracle `1c9f323`); the one divergence is the frozen oracle's hard-coded 0.1 pip
  sweep-grab tolerance, which is not copied for 0.01-pip pairs. Before, on XAU
  only 3/28 FVG, 34/91 iFVG, 127/183 supply-demand and 4/4 order-block decisions
  coincided with the oracle, with 11 to 97 extra firings each. Confirmed XAU
  supply/demand opportunities on the replay capture fall from 193 to 147.
- Fixed a GBPJPY frame mismatch found by that comparison: the instrument's
  `analysis.levels.minimum_key_touches: 3` reached only the Key Level strategy, not
  the key levels the zones are scored against; it now applies to both, as in the
  frozen analysis.
- XAU now observes but does not trade `ifvg` and `liquidity_sweep`
  (instrument-owned `overrides.execution.go_opportunity.observe_only_strategies`):
  Go still produces them, Algo Bot records `execution_contained` and builds no
  plan, and the engine leaves them out of arbitration. Both lost on XAU in both
  independent windows reviewed; Liquidity Sweep has no Python predecessor to
  prove against, and iFVG now matches the oracle but matching is not evidence that
  it earns on XAU. Remove a name to re-enable it.
- Range Sweep v3 is the Go port of the frozen XAU M5-setup/M1-confirm scalp lane
  (range width gate, dealing-range position, edge-touch sweep and reclaim,
  structural stop, scalp stop/target book), sharing one scalp context with
  Breakout Retest (`strategyutil/scalpcontext.go`). Proven on real and
  Python-generated synthetic M1 captures (`test/scalpparity`, 0 mismatches), so
  it executes on XAU again. Range Sweep stays XAU-only.
- Liquidity Sweep v3 is rebuilt on the frozen frame's liquidity grabs and pools
  through the shared detector-contract qualification instead of the former
  simplified sweep test. It stays contained on XAU.
- Auto-algo XAU orders with a tight structural zone now get a separate-leg
  ladder: `widen_tight_xau_zone` stretches a zone narrower than the configured
  minimum (capped at half the stop distance) so the entry still splits into two
  distinct limit legs instead of collapsing to one order. FX and legacy routes
  are unchanged.
- Fixed manual /algo pending orders surviving the end of the trade day: the
  executor now withdraws every resting entry leg of a `cancel_on_expiry` plan
  once its entry validity ends (keeping any filled position), and retires the
  plan when nothing is open. Previously `plan_expired` only blocked new
  submissions, so unfilled ladder legs stayed on the book.
- Restored the independent Go `break_retest` strategy and completed Range
  Edge, and proved all five detector-contract strategies (`break_retest`,
  `range_edge`, `snap_back`, `momentum_ride`, `fade_scalp`) against the frozen
  Python oracle (`1c9f323`): every decision on the committed XAU, GBPUSD and
  USDJPY captures now agrees on presence, direction, entry band, confluence
  stars and touch/confirmation bars.
- Fixed parity bugs found by that comparison: the regime range-height test used
  the last ATR instead of the median; the zone-score confluence path cut stars
  at the wrong ratios (11 of 193 sampled XAU demand/supply opportunities drop
  from two to one star, as the frozen detector computed them); `snap_back` used
  an extension of 2.0 ATR instead of the frozen 1.5; `momentum_ride` required an
  opposing-liquidity target the frozen detector never required.

### Added
- `internal/legacyread`: the detector-contract read (frozen bounded windows,
  legacy swings/structure, scored zones, liquidity pools and grabs, sessions,
  trendlines, scalp barriers/ranges, regime, momentum and higher-timeframe
  bias), computed from the canonical closed candles and configured under
  `analysis.legacy_read`.
- A permanent detector golden generated from the frozen oracle and a Go test
  that replays the captures and compares every closed bar
  (`analysis-engine/test/detectorparity`), plus unit coverage for the ported
  primitives (compensated sums, pandas-compatible ATR, zone scoring, liquidity
  grabs, scalp structure) and for every detector scenario.

### Removed
- The V6 `TradeCandidate` execution path is gone; TradePlan V8 is the only
  order contract. cTrader Engine's `AutoTradeEngine` is now a thin session
  shell (broker session, plan polling, adoption, owner commands) and ~15k lines
  of candidate processing, scale-in, range-box, flip, group-plan, lease and
  recovery code were deleted with their tests. Python lost the candidate
  publisher (`candidate_publish`/`candidate_execution_state`; the cycle lock and
  ranked publication live on in `cycle_publish`), the V6 position/group-plan
  readers, and the zone-cooldown status line. Redis keys
  `auto_trade:candidates`, `auto_trade:position*`, `auto_trade:group_plans`,
  `auto_trade:daily:*` and the `runtime.execution_contract.mode`,
  `candidate_version` and ~45 other V6-only config leaves no longer exist.

### Changed
- Owner-armed manual `/algo` signals now execute as TradePlan V8
  (`app/signals/manual_plan.py`): the owner's exact zone, stop and take profits
  are declared as absolute prices (80/20 shallow/deep ladder, single limit for
  FX or `/1r`, break-even after TP1, stop to the owner's TP1 after TP2).
  `/trade_close`, `/trade_close_auto`, `/trade_sl`, `/auto_close_all` and
  `/trade_cancel` act on the V8 plan runtime; manual events are labelled
  `algo_manual` and exempt from the autonomous exposure rules. Differences from
  V6: sizing is the V8 equity table (the V6 per-signal volume multiplier is
  `risk.risk_multiplier`), the fixed risk leg is XAU-only, and the owner's
  `/auto_pause` now holds V8 submissions.

### Fixed
- Autonomous opposite-direction exposure is now owned per instrument in
  `instruments.yml` (`exposure.opposite_position`): FX never allows an opposite
  position on the same symbol at any distance, and XAU allows one only when the
  entry is at least 150 pips (inclusive) from every existing opposite group.
  Strategy, family and scalp status no longer bypass it; the scalp bypass and
  its `opposing_active_too_close_ignored_scalp` reason, and the price-based
  `opposing_minimum_separation_price` leaves, are removed. cTrader Engine
  independently enforces the same rule before any broker order, against tracked
  plan state plus actual broker positions and pending orders. New reject codes:
  `fx_opposite_position_not_allowed`, `xau_opposite_position_too_close`.
- Algo Bot now arbitrates only fresh, execution-admitted Go opportunities, so
  stale full-book Go arbitration cannot suppress an executable setup. Close
  opposite-side quality ties use Go's unique with-bias direction.
- XAU reaction entries now match Manual Algo's 80/20 geometry after price has
  entered a zone: L1 fills at market and L2 rests at the midpoint of the
  remaining better-price band. Market-watch entries also cap their adverse
  edge at the policy-planned entry, preventing broad Liquidity Sweep zones
  from silently permitting an 80-pip fill risk when policy planned 50 pips.
- Go confluence now publishes exact Fibonacci-level and Grade-A swept-pool
  provenance. Python no longer recalculates displaced barriers from OHLC.
- Removed the unreachable pandas auto-scalp detector and retired the duplicate
  automatic Fade Scalp and non-scalp Break & Retest labels.
- Go opportunities now carry an M15 higher-timeframe fallback when H1/H4 are
  unavailable, and a missing higher-timeframe bias is treated as neutral
  instead of suppressing an otherwise executable setup. Box Breakout and
  Breakout Retest also accept a valid retest within three closed bars rather
  than requiring it on the breakout bar.
- Go-origin M1 scalp opportunities now use the Go structural target as an available-room ceiling while Algo Bot execution policy publishes a bounded 1R or 1R/2R broker target book; a distant opposite range edge can no longer become a single oversized scalp TP.
- Thin Go-origin XAU FVG/iFVG structures now receive a policy-owned 30-pip execution band for shallow/deep entry planning while retaining the exact raw Go zone as TradePlan structural provenance.
- Execution-time arbitration no longer lets a *waiting* setup suppress one that
  can execute. A BUY/SELL direction conflict now only counts between intents
  whose executable quote is inside their entry contract (`ExecutionIntent.
  executable_now`, computed by the same `_execution_quote_access` helper the
  plan builder uses); waiting intents of the winning direction stay in the
  fallback order so their retest state keeps advancing. Production 2026-09-30:
  607 of 1183 route outcomes were `opposite_direction_conflict` suppressions,
  but only ~12% of the suppressed intents had the quote inside their zone; the
  rest were the ordinary "demand below, supply above, both waiting" picture.
- Removed the retired Python analysis/execution stack that no live code
  reaches (ADR-002: Go is the sole automatic technical-analysis path; Algo Bot
  only applies execution-time policy). Deleted ~10.5k lines / 21 modules:
  ZoneWatch execution (`zone_execution_cutover`, `zone_execution_runtime`,
  `entry_activation`, `direct_publish_same_cycle`, `scale_in_sizing`), the S14A
  shadow-mode evaluator and dry-run overlay (`analysis_client/shadow*`,
  `go_shadow_policy`), and the M1 scalping runtime and research/replay tooling
  (`scalping.runtime/strategies/microstructure/activation/ranking/rollout/
  research_stamp/unified_context/replay*/mad_replay/lab_event_builder/
  math_strategies/performance`), together with the tests that only exercised
  them. No live behavior changes: none of these modules was imported by
  `app.main`, an operational script, or any live loop (static import graph with
  package-`__init__` semantics, cross-checked against
  `s13_legacy_classification.py`, which now reports 0 unreachable legacy
  modules).
- Analysis-engine now owns the opposing-structure barrier book and the
  higher-timeframe momentum fallback, and no longer publishes invalid
  opportunity geometry:
  - The Redis zone book carries a Go-computed `barriers` array (live zones,
    M5/M15/H1, execution-width gate, same-side merge, cross-side
    reconciliation; `internal/barrier`, parity-tested against the Python
    StructuralBarrierBook). Algo Bot adapts it and no longer re-derives or
    normalizes structure for Go-origin matches - the Python fallback and the
    width/merge code added in #670 are removed. A book without `barriers` is
    unavailable, exactly like a missing key.
  - When an H1/H4 frame's structure is undecided, its bias falls back to that
    frame's ATR-normalized price momentum (`internal/momentum`, a port of
    `momentum_state`; layer `momentum`; new `analysis.momentum.*` config).
    Decided structure is never overridden. On the 2026-09-29 XAU range this
    recovers ~59% of the bars the bot previously rejected with
    `higher_timeframe_bias_unavailable`.
  - `confluence_zone` no longer publishes zero-width entry bands, `key_level`
    and `liquidity_sweep` keep their stop beyond the whole entry band, `crt`
    skips setups with no reward left, and `Candidate.Validate` enforces the
    v1 contract geometry so a defect drops the candidate at the source instead
    of publishing an event Algo Bot must reject (105 rejections in 30 hours).
- Go opposing-structure books no longer wall in FX execution with stale M1 or
  oversized zones: lifecycle epsilon is now ATR-scaled instead of treating
  `0.05` as raw price, zone-book entries carry timeframe ATR, and Algo Bot
  applies the canonical M5/M15/H1 width, merge and cross-side reconciliation
  rules before structural target-room evaluation. Go-origin scalp/range
  setups also retain the same native-room opposing bypass as other origins.
- Auto Algo now applies the execution policy to Go-origin opportunities: Go's
  single technical target no longer collapses XAU's configured 1R/2R/3R/4R
  ladder, and non-scalp XAU entry legs use Manual Algo's rounded shallow/deep
  80/20 geometry plus the Manual Algo-style equity-tiered RISK leg. FX entry
  precision, routing and risk-leg exclusion remain unchanged.
- analysis-engine container no longer crash-loops on start: the privilege-dropping
  entrypoint added with persistent logging had no default command, so `su-exec`
  ran with nothing to execute. The image now defaults to `/app/analysis-engine`.
- Go analysis-engine logging now honors the shared LOG_LEVEL contract and
  repairs bind-mount ownership before dropping privileges, so persistent
  analysis logs are written after a clean deployment instead of silently
  falling back to stderr.
- Removed the obsolete Python/Go scope-authority module, grant/rollback CLI,
  acceptance tables, and cutover tests. Kafka lifecycle delivery is the live
  Go-analysis boundary; `origin:go` is provenance only and no operator grant
  can block or enable a strategy.
- Analysis Engine's `key_level` strategy now ports the legacy Python
  detector's role classification (support/resistance/broken, `internal/
  keylevel.Role`, already existed but was never wired up) and its
  opposing-zone-contradiction logic (a real supply/demand zone overlapping
  a level's band widens the reaction window and lets confirmation, not a
  price-position guess, pick the direction), plus real closed-bar rejection
  confirmation. Previously a naive "price above the level = Buy" proximity
  check with no confirmation and no structural awareness. Full-capture
  replay against the committed real XAU capture now discovers 1731 total
  candidates versus 1702 before (golden regenerated).
- The worker's execution-time opposing-barrier/target-room recheck
  (`evaluate_structural_target_room`, called from `_publish_trade_plan_v8`)
  is no longer a silent no-op for Go-origin matches. The Go-origin fast path
  introduced with #655 hardcoded `frames={}` and
  `htf_zones=htf_levels=[]` for every Go-origin plan, believing Go being the
  sole technical producer made the check redundant; it actually just left
  the check with nothing to evaluate against, for all 19 reviewed
  strategies. Frames are loaded and `_htf_zones`/`_htf_levels` computed
  unconditionally again, restoring pre-#655 behavior.
- Analysis Engine no longer aliases multiple Flip zones formed by distinct
  structural breaks on the same candle to one ID, preventing a fatal duplicate
  `flip_zone` opportunity during Redis recovery and the resulting restart loop.
- Completed the Go-to-policy adapter registry for all 19 enabled strategies,
  including Demand, all remaining XAU strategies, and the M1-confirmed FX
  strategies. Each adapter preserves its Go-owned direction, evidence,
  timeframe, geometry, invalidation, and target contract; non-Go matches are
  rejected at the final automatic-publication fence.

### Added
- Analysis Engine now publishes its own live per-symbol zone book to Redis
  (`analysis:zone_book:{SYMBOL}`, 20m TTL) after every accepted closed-bar
  dispatch, flattened from the same `zone.Zone` state its Supply/Demand
  detectors and Key Level's own opposing-zone check already compute — no
  new detector, no extra read, the existing bar-ingestion Redis connection
  reused for the write. The worker's opposing-barrier/target-room recheck
  now prefers this live Go-sourced read over its own OHLC recompute for a
  Go-origin match specifically (`app/autotrade/go_zone_book.py`), falling
  back to the Python recompute when Go has not published or the read fails
  to parse; a Python-origin match is unaffected. See
  `docs/redis-contract.md`'s "Analysis Zone Book" section for the schema.
- Phase S11 remediation: durable opportunity publication ledger/outbox with
  stable retry IDs and creation-before-terminal acknowledgement ordering;
  bounded no-consumer-group `shadow-audit`; semantic Python-Go comparison
  harness; causal strength for FVG/iFVG/breaker/flip zones; stable canonical
  key-level identity; explicit formation/first-observation timestamps and
  observed timeframe; and concrete factories/tests/specifications for all 12
  remaining approved V2 strategies. Their prior disabled rollout state is
  superseded by the live Go-driven Kafka consumer described below.
- Analysis Engine V2 Phase S3 canonical Zone domain: per-origin
  Supply/Demand, Order Block, FVG/iFVG, Breaker, and Flip primitives with
  explicit lifecycle and relevance state, wired into `SymbolState`,
  `MarketContext`, and immutable analysis snapshots.

### Changed
- Go Analysis Engine is now the only automatic technical-analysis producer:
  removed the selectable authority/arbitration switches and the remaining
  retired Python detector, scanner, market-map, zone, range and scalping
  publication graph. Algo Bot still owns execution policy, risk, lifecycle
  management and TradePlan V8 publication, with a final non-Go provenance
  fence at that boundary.
- Go is the sole automatic technical-opportunity source. `config/apexvoid.yml`
  sets the live Kafka consumer on, and automatic startup requires that path plus
  Kafka (`app/analysis_client/startup_gate.py`; Manual-Algo-only deployments
  with `runtime.auto_trade.enabled=false` are not gated). The consumer has no
  Python or shadow selector, and the closed-bar dispatcher no longer runs the
  Python scanner or M1 scalping discovery. The worker consumes only Go-origin
  matches, so a leftover Python match in Redis cannot trade; it retains
  execution-time quote, spread, risk, exposure, and order checks. Per-scope
  grant/acceptance rows and the old authority fence are removed entirely.
- The one-time `manual_algo_charts` cleanup now refuses `--apply` without a
  new archive path, locks the table, atomically archives schema plus all rows,
  logs the archive SHA-256, and only then drops the obsolete table. Production
  execution remains a separate authorized deployment operation.
- Analysis Engine V2 strategy rebuild, Phase S1: removed the obsolete
  `manual_algo_chart` OHLC-snapshot feature (Redis M1/M5/M15/H1 windows
  captured around owner `/algo` issue/fill/close events, kept for later
  formula fitting), per
  `apexvoid-bot-prompts/rebuild-strategies.md` §58–§68. Deleted
  `algo-bot/app/signals/manual_algo_chart.py`,
  `algo-bot/app/scripts/backfill_manual_algo_charts.py`, and
  `algo-bot/app/scripts/manual_formula_replay.py` (entirely dependent on
  the table, no rewrite path without it) plus their dedicated test files
  outright — no stubs, no deprecation wrappers. Removed
  `manual_algo_charts`'s table/index/column creation and all
  read/write/delete call sites from `algo-bot/app/persistence/store.py`
  (`upsert_manual_algo_chart`, `load_manual_algo_charts`/
  `load_manual_algo_chart_rows`, `_safe_snapshot_manual_chart`, and the
  5 call sites across `store_manual_signal`/`close_leg`/
  `finalize_manual_group`/`set_execution_fill`/`close_manual_signal`,
  plus the hard-delete line in `delete_manual_signal`). Added
  `algo-bot/app/scripts/drop_manual_algo_charts.py` — a standalone,
  explicitly-invoked (`--dry-run`/`--apply`) migration that logs the
  row count before dropping and verifies `to_regclass` returns `NULL`
  after, since this repo has no migration-file tooling and folding a
  `DROP TABLE` into `init_db()`'s idempotent startup block would run it
  on every boot. Verified end to end against a disposable Postgres
  container (dry-run reports count without dropping; apply drops and
  confirms; re-running against an already-dropped table is a clean
  no-op; `init_db()` still runs clean afterward). Updated `docs/schema.sql`
  and prose references (`docs/deployment.md`, `docs/bot-commands.md`,
  `docs/architecture.md`, `docs/architecture/algo-bot.md`,
  `docs/architecture/migration-map.md`); two `docs/history/` records
  kept with a note marking the feature removed, since their actual
  content (a lookback-window measurement lesson; a config-tune
  withdrawal's statistical reasoning) is still relevant. Regenerated
  `contracts/configuration/environment-usage.generated.json` (drops the
  two deleted scripts' env-var references) — running the full generator
  also incidentally caught up `runtime-manifest-example.generated.json`
  to `config/apexvoid.yml`'s already-current `backfill_bars`/
  `bars_window_max: 2000` (stale since `fde92eb`, unrelated to this
  change), fixing 3 pre-existing `pytest` failures
  (`test_config_catalog_v2.py`, `test_config_runtime_manifest.py`) as a
  side effect. Full `pytest -m no_database` diffed against a fresh
  `origin/master` baseline: 0 new failures.
  **Not touched**: `manual_signals`, `auto_trade_fills`,
  `auto_trade_results`, `signal_posts`, `pips_log`, TradePlans,
  execution records, journals — this purge is scoped only to the
  OHLC-snapshot duplicate feature. The destructive migration itself is
  not run by this PR — it's a standalone script for the owner to invoke
  when ready.
- Analysis Engine V2 strategy rebuild, Phase S0: added
  `docs/analysis/strategy-v2-catalog.md`, the required legacy-strategy
  semantic audit (`apexvoid-bot-prompts/rebuild-strategies.md` §7) that
  must precede any Go strategy implementation. Classifies all 32
  `algo-bot/app/autotrade/strategy_names.py` entries plus the
  `auto_algo.strategies.*` config leaves against the actual live
  detector registry (`detectors.py`'s `LIVE_DETECTOR_REGISTRY`, not just
  names) — REBUILD/SPLIT/MERGE/RENAME/TECHNIQUE_ONLY/
  CONFLUENCE_COMPONENT/RETIRED/HISTORICAL_ALIAS per entry. Flags four
  judgment calls for owner confirmation before Phase S2 locks the
  catalog: iFVG's inversion semantics, CRT as independent vs. confluence
  component, Break & Retest as independent vs. merged into Trendline,
  and Fade Scalp's relationship to a possible `LiquiditySweepStrategy`
  identity (its `_level_grab`/structural-reaction logic is the strongest
  existing candidate for that thesis, found by reading the real
  detector code rather than assuming from the name). Docs only — no Go
  or Python code changed in this PR.
- Kafka live pipeline: `ctrader-engine` now publishes acknowledged closed-bar
  events to the configured V3 topic before persisting the Redis bar, and the
  Go `analysis-engine` consumes that topic with at-least-once handling. Startup
  history remains Redis-only; reconnect catch-up is published chronologically.
  Added the pinned single-node KRaft broker, explicit topic provisioning and
  drift verification, analysis-engine readiness endpoint, local/production
  Compose wiring, and the analysis-engine image to deploy CI.
- `analysis-engine`: centralized Go tests from colocated
  `internal/<pkg>/*_test.go` files into `test/<pkg>/`, one directory per
  domain (`test/config`, `test/indicator`, `test/market`), matching this
  migration's own domain-boundary convention. Each moved test became a
  black-box `<pkg>_test` package against its package's exported API; the
  one test that read an unexported field (`Document.raw`, in the configuration rollout6
  fixture-parity test) now uses a new exported `Document.Raw()` accessor
  added for exactly that purpose, and the one test that constructed a
  `Document` via an unexported struct literal was rewritten to build it
  through `ResolveDocument` instead, matching its neighboring synthetic-
  fixture tests. No production code path changed. `gofmt`/`go vet`/
  `go build`/`go test ./... -race` (whole suite) clean, all 28 subtests
  passing. See `docs/configuration-v3-migration-audit.md`'s "Go test
  layout" note for the full rationale.
- Configuration V3 configuration rollout6: automated cross-language parity. One test
  per language (`algo-bot/tests/test_config_v3_cross_language_fixture.py`,
  `analysis-engine/internal/config/v3_fixture_parity_test.go`,
  `ctrader-engine/tests/ConfigurationV3Tests.cs`'s
  `ResolveDocumentMatchesCanonicalFixture`) proves that language's real
  V3 reader (configuration rollout3/C4/C5) reproduces
  `contracts/configuration/examples/resolved-production-v3.json` — the
  canonical fixture `config/scripts/resolve_reference.py` already
  generates and schema-validates — when resolving the real
  `config/apexvoid.yml` for production. Not one shared function called
  three times: four independent implementations of §14 (the reference
  resolver plus Python/Go/.NET), run against the same input, checked
  against one shared arbiter. Found and handled a real cross-language
  comparison gap along the way: Go's `yaml.v3` and the new .NET parser
  both distinguish `int`/`long` from `float64`/`double` by source syntax
  (`3` vs `3.0`), but `encoding/json`/`System.Text.Json` always decode a
  JSON number to the float type — both new tests add an explicit
  int→float normalization step before comparing (Python needs none;
  `3 == 3.0` is already `True` there). All three pass; full Go/.NET
  suites clean; Python's 44 pre-existing `FAILED` names all already in
  the session's established baseline (0 new failures — this session's
  sandbox has no reachable Postgres/Redis, so an unfiltered full run
  shows many more `ERROR`s than that baseline, all infra-unavailability,
  not caused by this change).
- Configuration V3 configuration rollout5 (.NET): `ctrader-engine/src/ConfigurationV3.cs`
  + `MinimalYamlParser.cs` are a third independent reader for the same
  §14 include/merge/overlay spec, hand-rolled (no reflection, AOT-safe by
  construction — `CTraderFeed.csproj` publishes Native AOT/trimmed/self-
  contained, and this project already hit one AOT-only reflection crash
  this parser has nothing analogous to trigger). `GeometryFor`/
  `LiveInstruments` mirror Go's narrow proof-of-pattern scope exactly (4
  fields). **Deliberately NOT wired into the live path** —
  `AutoTradeOptions`/`generated runtime state`/`ManifestRuntimeFactory`
  are untouched and still drive real broker order execution exactly as
  before. `ResolvedAutoTradeProjection` alone carries 100+ live fields;
  reaching Python's 890/890-leaf verification rigor for that surface by
  hand, without a reflection-based deserializer, is future work, not
  rushed here — this is the one runtime in the migration placing real
  orders with real money (§41). 24 new tests
  (`ctrader-engine/tests/ConfigurationV3Tests.cs`) read the real
  `config/apexvoid.yml`/`apexvoid.demo.yml` directly, confirm
  correct pip size/digits for all 5 live instruments, include-graph
  error handling matching the Go/Python suites, and parser-level
  coverage of the YAML subset `config/*.yml` actually uses (block
  mappings/sequences, inline flow lists, and — discovered by the first
  real test run — bare flow mappings, since `environments/production.yml`
  is, in its entirety, an intentionally empty `{}`). Full suite: 738
  passed, 45 pre-existing `REAL_REDIS_URL`-required failures (unchanged
  baseline), 0 new failures.
- Configuration V3 configuration rollout4 (Go): `analysis-engine/internal/config` now
  reads `config/apexvoid.yml` directly (`gopkg.in/yaml.v3`, a real
  include/merge/overlay implementation matching §14 — the same spec
  Python's `v3_root.py` and `config/scripts/resolve_reference.py` already
  implement). `GeometryFor`/`LiveInstruments` replace the old
  `generated runtime state`-JSON reader entirely — `manifest.go`/
  `geometry.go`/`manifest_test.go`/the manifest-example testdata fixture
  deleted, not kept as a fallback (no manifest-or-YAML mode selection).
  13 new tests read the real `config/apexvoid.yml`/`apexvoid.demo.yml`
  directly and confirm correct pip size/digits for all 5 live instruments
  plus include-graph error handling. `gofmt`/`go vet`/`go build`/
  `go test`/`go test -race` all clean. analysis-engine still isn't wired
  to Redis or any live decision path, so this is the lowest-risk of the
  three languages' cutovers by construction — confirmed before deleting
  the old reader.
- Configuration V3 configuration rollout3 for Python (see `docs/configuration-v3-migration-audit.md`'s
  configuration rollout3 update) — a real, wired cutover, not another shadow layer.
  `algo-bot/app/configuration/v3_root.py` resolves `config/apexvoid.yml`'s
  include/overlay chain for real and un-consolidates it back into the
  exact shape `ApexVoidConfig` already expects; `config_file.py` uses it
  automatically whenever `APEXVOID_CONFIG_FILE` points at a V3 root
  document (detected by an `includes:` key), and is a no-op otherwise —
  inert wherever `APEXVOID_CONFIG_FILE` still points at `apexvoid.yml`,
  including actual ansible-driven production, which this repo does not
  control and which is unaffected until that separate deployment config
  is updated. Proven byte-for-byte identical to the old resolver for
  production (890/890 leaves, permanent regression test:
  `tests/test_config_v3_parity.py`). Found and fixed one real bug along
  the way: the old resolver's CONFIG_FILE layer silently defeated 7 of
  the `demo` profile's own 48 assignments whenever `apexvoid.yml`
  also declared an explicit value for that field (which it did for all
  7) — production/`conservative` is unaffected (empty assignment list,
  hence the 890/890 exact match), but local/dev's `demo` profile now
  actually gets the behavior it was always supposed to.
  `docker-compose.yml`'s `bot` service now points at the new
  `config/apexvoid.demo.yml` (mounts all of `./config`) instead of
  `apexvoid.yml`, with `ApexVoid environment selector`/
  `AUTO_TRADE_MAPPED_ZONE_ENABLED`/`AUTO_TRADE_MARKET_MAP_GUARD_ENABLED`/
  `LOG_DIR`/`LOG_RETENTION_DAYS`/`LOG_FILE_ENABLED`/
  `APEXVOID_RUNTIME_MANIFEST_FILE` (confirmed zero real consumers in
  `bot`) removed from its environment. `.env.example` regenerated via the
  project's own generator (not hand-edited) to contain only
  `APEXVOID_CONFIG_FILE` and real secrets. `configuration generator`/
  `ctrader-engine` unchanged — .NET still depends on
  `generated runtime state` until configuration rollout5.
- Configuration V3 configuration rollout2 (see `docs/configuration-v3-migration-audit.md`'s
  configuration rollout2 update). Cleaned the configuration rollout1 categorized YAML itself: removed
  three global price-denominated geometry defaults that were byte-identical
  to XAU's own instrument-pack values (`analysis.zones.merge_max_width`/
  `confluence.merge_gap_price`, `auto_algo.risk.exposure.
  opposing_minimum_separation_price`) after confirming their live Python
  consumers already resolve per-instrument; removed duplicated symbol/feed
  lists (`analysis.scanner.symbols`, `analysis.ctrader_feed.*`) that
  should derive from `instruments.yml`; removed `telegram.presentation.
  seq_reset_tz` as an independently-set value (now derived from
  `runtime.timezone` — confirmed the same one operational timezone via a
  13-call-site grep, not narrowly Telegram-scoped); surfaced 5 previously-
  hidden Python schema defaults as explicit YAML (unchanged values);
  converted 9 CSV-string fields to native YAML lists; converted every
  dotted-key override in `instruments.yml` to nested mappings. Added
  `contracts/configuration/apexvoid-config-v3.schema.json` (JSON Schema,
  `additionalProperties: false`) and a reference include/merge/overlay
  resolver (`config/scripts/resolve_reference.py`) that produces and
  validates `contracts/configuration/examples/resolved-production-v3.json`.
  `config/scripts/verify_stage_c2_parity.py` documents and verifies all 26
  individual divergences from configuration rollout1; `config/scripts/config_check.py`
  runs everything as one command. `config/apexvoid.yml` and the
  generated `generated runtime state` remain the sole live, unmodified
  authority — no Python/Go/.NET runtime code changed, nothing here can
  affect production. configuration rollout3 onward (direct readers replacing the live
  path, cross-language parity, cutover, deletion) explicitly deferred —
  see the audit's "What this update does not do, and why."
- Renamed the XAU instrument pack/policy from `xau_fixed_2r_v1` to
  `xau_fixed_4r_v1` (owner-directed 2026-09-22: "XAU already trade with
  4R already" — the name had gone stale since the 2026-09-15 change to
  auto XAU's 1R/2R/3R/4R targeting ladder; the enforced contract itself,
  `_XAU_FIXED_4R_TARGETING`, is unchanged). Also renamed the two FX packs
  for a consistent `<instrument-class>_fixed_<R>r_v1` naming template
  across all three packs (owner-directed: "FX pair keep 2R but naming it
  better"): `fx_usd_major_v1` → `fx_usd_major_fixed_2r_v1`,
  `fx_jpy_cross_v1` → `fx_jpy_cross_fixed_2r_v1` — the FX policy shape
  itself (`fx_fixed_2r_v1`/`fx_fixed_2r_frontload_v1`) was already
  accurate and is unchanged. Pure rename, no targeting/risk behavior
  change; `config/apexvoid.yml`, `app/configuration/models/
  instruments.py`, generated manifest artifacts, and docs updated
  together.

### Added
- Started the Go analysis-engine migration (`analysis-engine/`, see
  `apexvoid-bot-prompts/rebuild-analysis-engine.md`). Stage 0 audit
  (`docs/go-analysis-migration-audit.md`) traces the Python computation
  graph and documents every duplicate/divergent calculation found,
  including a previously-undocumented one: two live ATR formulas
  (`math_utils.atr_series`'s simple rolling mean vs `indicators.atr`'s
  pandas_ta Wilder/RMA smoothing) diverge ~6.7% on real XAU M5 data and
  feed different parts of the same detection pass. Stage 1 (domain types:
  `Candle`, `CandleWindow`, `Timeframe`, `Geometry`, manifest loader) and
  the start of Stage 2 (`TrueRange`, both ATR formulas, `AtrAt`/
  `AtrScalar`) are ported with golden-master parity tests against real
  Python output. Python remains the authoritative, unmodified reference
  implementation — nothing here changes live behavior.
- Started the Configuration V3 migration (see
  `apexvoid-bot-prompts/rebuild-configuration-architecture.md`). configuration rollout0
  audit (`docs/configuration-v3-migration-audit.md`) inventories every
  configuration source across Python/Go/.NET/deployment: 561 non-secret
  Python catalog fields are ENV-overridable today (precedence:
  ENV > CONFIG_FILE YAML), 3 (`ApexVoid environment selector`,
  `AUTO_TRADE_MAPPED_ZONE_ENABLED`, `AUTO_TRADE_MARKET_MAP_GUARD_ENABLED`)
  are actually wired in `docker-compose.yml`/`.env.example` today, and
  .NET's `ctrader-engine` has a full second, independent ENV-based config
  system (`AutoTradeOptions.EnvironmentResolver`) kept alive only for
  parity-checking against the manifest path. configuration rollout1: `config/apexvoid.yml`
  (898 lines, single file) split into `config/apexvoid.yml` (root) plus 10
  categorized files and 2 environment overlays, every one of the 550
  resulting leaf values mechanically parity-checked against the old file's
  effective value (`config/scripts/verify_stage_c1_parity.py`, all match).
  `config/apexvoid.yml` and the generated `generated runtime state`
  remain the live, unmodified authority — no runtime reads the new files
  yet (that's configuration rollout3/C4/C5); nothing here changes live behavior.

### Fixed
- Every executable card carried a "→ Executor owns mechanical entry and
  risk enforcement." footer that said nothing the rest of the card didn't
  already convey, and survived every later state of the message (SETUP
  FORMING → QUEUED → ORDER ACTIVATED rewrites only the head line, never the
  body) - owner-reported 2026-09-22 on a live ORDER ACTIVATED card still
  carrying it. Dropped from `scanner._format_detection`.
- A `tp_booked` card for a plan with 2+ targets carried nothing to say TP2+
  was still pending. Owner-reported 2026-09-22 (live GBPJPY card: "TP1 ...
  Achieved +16.0 pips" with TP2 never mentioned, read as "only one TP").
  The message's own trailing `(open/total)` counts open ENTRY legs
  (L1/L2), unrelated to target count, and was gated to terminal-close
  events only for the fields that could disambiguate it
  (`HighestBookedTargetIndex`). `TradePlanRuntime` now sends
  `HighestBookedTargetIndex`/`TargetsTotal` on every `tp_booked` event, and
  `delivery.py` renders "TP1 (1/2)" from those structured fields (never
  parsed from message text) on both the rich TP card and the compact
  manage-reply row.
- A live Supply Demand card carried a bare "• SD" reason line with nothing
  else on it. Owner-reported 2026-09-22.
  `technique_display_tags([instance.technique])` exists to join multiple
  techniques into one combined tag ("SD+OB") for a Confluence Zone band;
  called with a single-item list for an ordinary technique reaction it only
  re-abbreviated what the first reason line already named in full. Dropped
  the redundant line; the Confluence Zone band's own multi-technique tag
  usage is unchanged.
- A retired setup re-arms on a NEWER M5 confirmation. Technique / confluence
  matches keep one stable `match_id` per zone+direction, so once any plan on
  that zone was rejected its setup stayed INVALIDATED for good and every later
  signal there died at "durable TradePlan lifecycle is already terminal".
  `setup_lifecycle.rearm_setup` was documented as "the only way back" and
  nothing called it. Live 2026-09-21: a fresh, grade-A, with-bias Supply Demand
  SELL (M5-confirmed 18:20, activation allowed via the M5 path) was refused
  because the same `match_id` had been retired at 15:39. The cutover now
  re-arms an INVALIDATED/EXPIRED setup before publishing when the candidate's
  M5 confirmation closed more than 5 minutes after the setup died (same rule as
  ZoneWatch re-formation). CONSUMED / CANCELLED setups never re-arm. The
  soft-reject cooldown now keys on match + confirmation stamp, since the
  match_id alone cannot tell a fresh reaction from the retired one.
- A plan reject retires the MATCH, not the ZONE. The cutover terminalized a
  ZoneWatch on any publish result with `status=invalidated`, and that status is
  returned whenever the match's setup is retired - for every plan-build reject
  (fixed-RR room, same-direction active, news, entry inside an opposing zone,
  stop distance) and for the retired match's own "durable lifecycle already
  terminal". Live 2026-09-21: one valid, M5-confirmed, with-bias tier-A Key
  Level SELL zone was terminalized three times in an hour, the last time at
  17:21 by the retry of a match already retired at 16:55. Only zone-level
  reasons now terminalize a zone: `structure_invalidated`,
  `zone_decisively_broken` and the stop-geometry errors. Any other reject with
  a retired match sets the match-bound cooldown (600 s, cleared by a fresh
  candidate) and leaves the zone watching. Reasons that are price-dependent
  (stop distance, entry inside an opposing zone, barrier ahead) are unchanged
  from the previous fix.
- Price-dependent publish rejects no longer kill a zone, and the retry is
  bound to the match. Live 2026-09-21: a with-bias tier-A Key Level SELL passed
  activation on its M5 confirmation (`reaction_m5_authoritative_in_zone`,
  first real live activation since the M5 parser fix) and was then vetoed
  `v8_entry_inside_opposing_zone` because the bid (4344.915) sat on the zone's
  bottom edge inside a live M15 demand shelf (4339.92-4347.56). The zone was
  INVALIDATED, and 2 s later the retry hit "durable TradePlan lifecycle is
  already terminal" (`reason=invalidated`), which is a hard reject. The soft
  set from the stop-distance fix now also covers `entry_inside_opposing_*`,
  `entry_inside_ambiguous_*` and `opposing_barrier`, and the cooldown is stored
  as the rejected `match_id` (600 s) instead of a 60 s timer: the retired match
  waits for a fresh candidate (a new touch/confirmation bar mints a new
  `match_id`), while a fresh candidate proceeds immediately. The previous
  60 s timer let the same dead match retry into the hard reject. Geometry
  errors and all other rejects are unchanged.
- Two zone-relevance tests could never fail meaningfully. They call
  `evaluate_active_zone_watches` without the OHLC `source` production always
  passes (spot loop and bar dispatcher), so there was no ATR, nothing could be
  classed "dead", and `..._is_removed_not_expired` failed while
  `..._within_hysteresis_band_is_kept` passed vacuously. Both now pass a
  `RedisOHLCSource`, and the "kept" zone sits at 4.6 ATR (the old placement was
  6.1 ATR, past the 6.0 dead line). They are real-Redis tests that error under
  the newer pytest installed locally (`FixtureDef.unittest`); CI pins pytest
  7.4.4, which is how this surfaced once the file joined the CI allowlist.
- A stop-DISTANCE failure no longer kills a zone. `stop_exceeds_envelope_*` /
  `stop_exceeds_max_envelope` depend on where price sits inside the zone at that
  instant, but the cutover read them from a STATIC eligibility snapshot taken at
  discovery and INVALIDATED the zone for good (and again at publish time).
  Live 2026-09-21: a with-bias tier-A Key Level SELL (zone 4349.27-4354.73, M5
  `strong_reclaim` confirmed, confluence 3) was first seen with price on the
  zone's low edge, so the market leg was 68 pips from the structural stop (cap
  60) and the zone died, although it plans fine once price is mid-zone. Distance
  errors are now soft: activation ignores the stale static value, a publish-time
  distance reject sets a 60 s per-zone cooldown instead of terminalizing.
  Geometry errors (`stop_inside_entry_zone`, `stop_inside_opposing_zone`,
  `stop_not_beyond_planned_entries`, `protective_stop_unavailable`) stay terminal.
- A dead ZoneWatch zone can now re-form on a NEW reaction. An INVALIDATED or
  EXPIRED zone stayed dead for the full 7-day retention: every later detection
  at the same price bucket was refused
  (`zone watch cutover rejected ... reason=zone_watch_locked_or_terminal
  state=invalidated`, seen live on XAU Key Level SELL while price climbed back
  to the level, 2026-09-21). Zones now carry `terminal_at`; when a detection's
  M5 confirmation closes more than 5 minutes after the zone last died or was
  touched (`discover_zone_watch(confirmed_at=...)`), it is re-created as a
  fresh DISCOVERED record (touch count and episode reset,
  `last_rearm_reason=reformed_after_<state>`). A detector that merely re-sees
  the old structure (no newer confirmation) never revives it, a decisive
  closed-bar break still re-invalidates it, and CONSUMED (a trade was taken)
  never re-forms.
- The M5-authoritative activation fallback never worked in production. The
  scanner stores `m5_confirmation_bar_ts` as an ISO string
  (`2026-09-21T13:25:00+00:00`); activation's `_parse_confirmation_ts` was a
  bare `int()`, which returns None for it, and `quote_inside_fresh` treats None
  as "no fresh M5 confirmation". So despite
  `execution.activation.m5_authoritative_fallback: quote_inside_fresh`, every
  reaction setup still needed an M1 trigger inside a 2-bar window
  (`reaction_trigger_missing`, owner 2026-09-21: "why m1? m1 only for
  execution"). It now accepts ISO / pandas / numeric stamps via
  `parse_bar_timestamp`, so a setup with an M5 structural confirmation in the
  last 6 bars can activate while price is inside the zone; M1 stays the entry
  timing. All earlier guards (impulse-against, location, sweep-reclaim,
  proximal, opposing barrier) still run first. Existing tests only ever used
  numeric stamps, which is why this survived.
- `tests/test_structural_barrier_wiring.py` failed whenever run outside 07-11 /
  13-16 UTC (default schema enforces the reaction publish window; production
  config has it off): it now freezes the UTC hour like the publish suite. The
  CI allowlist (`tests/ci_autotrade_paths.txt`) now includes the activation,
  entry-location, technique-geometry/origin, wall-liveness, setups-report and
  barrier-wiring suites, which CI was not running.
- Opposing-barrier walls now exclude zones price has already accepted through.
  `_htf_zones` fed EVERY width-eligible M15 supply/demand zone to the TradePlan
  barrier guard, stamping touches but never checking that price had since
  closed through and stayed beyond it. Owner-reported 2026-09-21: a BUY was
  vetoed `v8_entry_inside_opposing_zone` ("entry 4355.58 inside supply
  4348.54-4356.44") - a Sep-17 zone touched 14 times that price had spent two
  days above; 3 of the 5 walls near price at that moment were dead. The wall
  list now uses the same hold-based validity as the technique layer
  (`not_invalidated`: tolerance, sweep-and-reclaim forgiveness, episode
  budget), so the two never disagree about whether a zone is alive. A swept
  and reclaimed zone stays a wall; touched-but-holding zones stay walls.
- Supply/Demand, Order Block and FVG technique instances are now built from
  UNMERGED zones, each with its own origin, touch history and break. They were
  built from the map-merge output, whose composite takes the EARLIEST member's
  origin, so a fresh zone that overlapped an old one was judged by the old
  zone's history. Owner-reported 2026-09-21 (XAU): the supply behind the -29 pt
  drop (origin 13:45, 4349-4357) and the one at the 13:20 top existed in the
  raw generator but were absorbed into a 06:20 zone that price had accepted
  above for two hours, so no technique instance ever existed there (every
  supply near price was rejected `not_invalidated`). Replay of that day now
  fires `supply_demand` SELL at the 13:25 top and iFVG/FVG SELLs through the
  drop; before, only Key Level did. The engine keeps the per-origin zones as
  `TimeframeAnalysis.technique_zones` (scored, incl. the multi-timeframe
  re-score); hand-built analyses without them fall back to the merged views.
  The map is unchanged. `mark_mitigation` is now vectorised (same result,
  verified against the original loop) - analysis build is ~15% faster.
- Manual algo runner stop after TP1 now sits at the ladder's DEEPEST planned
  entry instead of its own shallow entry. Owner-reported live 2026-09-21
  (manual 409, XAU SELL zone 4341-4344, SL 4346): only the shallow leg filled
  (0.08 @ 4341.04); TP1 banked half of it, the unfilled 4342.5 / 4344.5 legs
  were cancelled, and the runner's stop went to its own entry (BE+6 ticks,
  4340.98). A normal retest of the zone swept it for ~0 while price kept
  falling. The group-economic planner fell back to per-clip BE because the
  funded stop (4346.49) was no tighter than the original 4346. It now records
  the deepest planned entry (filled legs plus still-pending legs, before they
  are cancelled) and stops the runner there (4344.50). The economic stop still
  binds when tighter, an already-tighter held stop is never loosened, and a
  one-price ladder keeps the protected BE. TP2's shallow-entry trail is
  unchanged.
- Premium/discount no longer blocks trades that go WITH the higher-timeframe
  bias. Owner-reported 2026-09-21: XAU H1 bias was down and the map held a
  score-23 supply (OB + breaker + FVG, 4344-4356) just above price, but the
  gate compared price to a stale H1 box (4342-4369) and answered
  `sell_in_discount` (the top activation blocker, ~45k `activation_blocked`
  ticks; `buy_in_premium` ~41k). Premium/discount is a counter-trend
  safeguard, so a reversal / breakout-retest / unknown-archetype entry whose
  `bias_relationship` is `with_bias` is now continuation and passes the
  half-range and extreme bands. Counter-bias and neutral entries, and
  range-reversion / trend-pullback / momentum families, are unchanged. New
  `actionability.entry_location.with_bias_pd_exempt` (default on) restores the
  old behaviour when off.
- Supply/Demand, Order Block and FVG zones stopped being tradeable the moment
  price touched them or closed once through them. Owner-reported 2026-09-21
  (XAU chart: 4340-4352 demand tapped ~12 times in a week and held each time,
  yet the bot never traded it; `technique_sd` fired 26 times and
  `technique_ob` 18 since metrics began, vs 4190 for Key Level). Two rules
  were the cause. (1) `Zone.mitigated` means "touched once" and
  `collect_technique_instances` / `validate_technique_instance` discarded every
  mitigated zone, so a zone could only trade on its first tap. (2)
  `not_invalidated` killed a zone permanently on ONE M5 close beyond the far
  edge by more than 0.05 ATR - live XAU 4341.0-4352.9 demand died on Sep 18
  03:15 UTC when a candle closed 3.6 points under it (the liquidity sweep
  before the week's biggest rally) and then held on three further taps.
  A touched zone now stays tradeable while it still holds: a close only counts
  as a break when it is beyond the far edge by more than
  `analysis.techniques.invalidation_tolerance_atr` (0.5 ATR), a close-through
  is forgiven as a sweep when price returns to the zone side within
  `sweep_reclaim_bars` (6), a zone swept more than `max_break_episodes` (2)
  times is treated as noise, and `retest_max_touches` (30) is only a sanity
  cap. New env: `TECHNIQUE_RETEST_MAX_TOUCHES`,
  `TECHNIQUE_INVALIDATION_TOLERANCE_ATR`, `TECHNIQUE_SWEEP_RECLAIM_BARS`,
  `TECHNIQUE_MAX_BREAK_EPISODES`; setting them to 0/0/0/0 restores the old
  behaviour. Replay on live XAU bars: BUY supply_demand detections now fire at
  the 09:45 and 11:00 UTC taps of 4340-4352 that produced none before, with
  roughly one extra detection per ten bars overall (no flood).
- Key level touches now count wick touches, not only fractal swing points.
  Owner-reported 2026-09-21. `levels.key_levels` counted a touch only when a
  confirmed fractal swing sat in the cluster, so a wick that poked a level and
  was rejected without forming a fractal never counted (live XAU M5: 4369.43
  had 3 swing touches but 13 wick touches; 4346.18 5 vs 13; 4349.26 5 vs 18).
  The main analysis now passes the bars in and each level's touches become the
  number of distinct wick episodes into its band (`levels.wick_touch_episodes`:
  a bar counts when its range overlaps the band unless it opened on one side
  and closed beyond the far edge - a break, not a touch; consecutive bars are
  one episode). It only raises a level's touch count; it never removes a level.
- Auto ladder leg 2 could be a marketable limit that filled at the same price
  as leg 1. Owner-reported 2026-09-21: XAU Session Level BUY, zone
  4344.11-4348.65, quote 4346.68 - L1 and L2 both filled at 4346.83. The
  entry-price fix (#557) anchored leg 2 to the zone's near edge (4348.65); once
  price is already inside the zone that edge is on the wrong side of the market,
  so the "deeper" leg landed at 4347.29, ABOVE the quote - a BUY limit above
  the ask fills instantly. Leg 2 is now the deeper of the structural-edge
  ladder and the quote-anchored ladder (lower for BUY, higher for SELL), so it
  never sits closer to the market than the quote ladder would (applies to
  `market_with_limit_scale` and both `zone_scale` branches).
- Order Block detection never found reversal order blocks - it had never
  produced a single auto trade. Owner-reported 2026-09-21: XAU M15 demand OB
  at 4337-42 (the last down candle before a +18 impulse) was invisible to the
  bot. `zones._causing_bos` only accepted a `BOS` as the structure break that
  qualifies an impulse's origin candle as an order block, but an impulse that
  reverses the prevailing trend breaks structure as a `CHoCH`
  (`structure._break_kind`) - so every reversal OB, the most common kind, was
  discarded. It now accepts BOS or CHoCH. Verified on live production M15/M5
  bars: the 09-18 03:15 demand OB (4340.8-4344.8 body, 4334.3-4344.9 range on
  M15; 4336.1-4337.4 on M5) is now detected. Expect Order Block setups to
  start appearing in the watchlist and, once retested and confirmed, trading.
- Dead zones are removed from the ZoneWatch watchlist. Zones past the dormant
  band (`remote_atr`, 3 ATR) were only skipped and stayed listed forever - a
  BUY zone 8 ATR below a falling XAU market was still on the list. Beyond
  twice the dormant band (6 ATR) the record and its indexes are now deleted
  (not an EXPIRED transition, which is a dead end that blocks rediscovery),
  so the zone can be rediscovered if price returns. The band between 3 and
  6 ATR stays dormant-but-kept as hysteresis.
- A filled trade's root card is no longer deleted. Owner-reported
  2026-09-21: two XAU scalps filled and closed within minutes; with
  `delivery.telegram.delete_root_on_terminal` on, `kill_setup_card` deleted
  each root at close, and the close reply (threaded to it) was rejected as
  "message to be replied not found" and skipped - nothing was left in the
  channel for trades that really executed. `kill_setup_card` now retains the
  root for anything that filled or filled-and-closed - that is not a terminal
  setup, its card is left alone (position close passes `retain_root=True`;
  reject/expire/invalidate infer a fill from the card text/status line), so root
  deletion only applies to setups that never filled. A close reply whose
  root is gone now posts standalone instead of being dropped.
- Manual /algo runner never trailed after TP1 when the funded economic
  breakeven fell below the held stop. Owner-reported 2026-09-21 (manual 407,
  XAU BUY): one clip filled, TP1 banked half of it, and
  `StopTrailPlanner.PlanGroupEconomicBreakeven` solved a "funded" stop below
  entry (4354.04) - worse than the original 4355 stop - so it returned "no
  move" and the runner sat on its original stop until price swept it at a
  loss. It now falls back to the remaining volume's own protected breakeven
  whenever the economic stop cannot improve on the held one (it still never
  widens a held stop).
- Owner DM daily wipe deletes the owner's own messages again. The incoming
  journaling middleware removed 2026-09-17 is restored: the wipe now sweeps
  the owner's typed messages/commands as well as the bot's own, as intended.

- Restore equity-table sizing: non-scalp strategies use their own full lot
  level, while scalp uses the configured 1.5x volume-only multiplier. Snap-Back
  no longer applies its hidden 0.75 reduction, and the scalp multiplier no
  longer changes structural stop geometry.
- Let a fresh, M5-confirmed Key Level or Reaction setup activate while price
  remains inside its entry zone. This avoids rejecting brief valid retests
  solely because no new M1 candle had time to close; non-authoritative setups
  still require their normal M1 confirmation.

### Added
- `/algo_setups` now lists the bot's own scored MARKET MAP ZONES (major tier,
  within 8 M5 ATR, nearest first, with map bias) and marks whether ZoneWatch is
  already tracking each one. ZoneWatch only holds a zone once a detector has
  seen a reaction there, so the report said `coverage: GAP` while the map held
  a score-23 supply 7 points above price. Display only; nothing here arms or
  trades a zone, and a map failure never breaks the report.
- Trendline V2: immutable causal A/B anchors, independent forward reaction
  validation, slope/penetration/violation telemetry, and explicit line
  lifecycle (`tentative`, `confirmed`, `degraded`, `broken`, `exhausted`).
  The evidence follows scanner matches into TradePlan V8 for replay.
- Detection-time "math" telemetry (fib retracement ratio, momentum
  velocity/acceleration, dealing-range premium/discount position — the
  same values the root card's Math section already shows) now flows
  through to Postgres for auto algo (V8) trades. Owner: "collect data 2
  weeks to see if order that has good math quality can process well
  than other or not." These fields existed on `StrategyMatch`/the root
  card already but were dropped before reaching `TradePlan` - added to
  `TradePlanAnalysis` (Python) and the matching `TradePlan.Analysis`/
  `AutoTradeEvent` records (C#, `PublishEventCoreAsync` already
  republishes `ConfluenceV1`/etc. the same way), then to
  `auto_trade_fills` (4 new nullable columns, `store.py`). Joinable
  against `auto_trade_results.result_pips` via `group_id` once enough
  trades have accumulated. Purely descriptive — never a gate.
- New manual `/algo` suffix `/ 1r` for owner-personal trades that aren't
  for the channel: collapses any typed entry zone to the conservative
  edge already used for R sizing and books full volume at that single
  price, overrides any explicit `tp` with one target at exactly 1R, and
  arms broker execution on its own (`/ algo` not required). The root card
  and every later lifecycle update (fills, TP, close, SL moves) are DM'd
  to the owner instead of posted to the VIP/public channel, sent via the
  scanner/algo bot identity (the same one every other algo-armed root
  card already goes out through) rather than the main ApexVoid bot — the
  main bot's manual `/trade` handling stays command-management only
  (parse, persist, ack). Same `signal_posts` fan-out mechanism as the
  channel path, just addressed at the owner's chat id with `tier="vip"`
  so the daily `#seq` and inline Close button still work; deletes route
  through the matching bot too (a bot can only delete/edit messages it
  itself sent). New `manual_signals.personal_trade` column and
  `ManualTradeIntent.single_entry_override` field; no C# changes (the
  single-entry/single-TP execution path already existed for FX).
- Opt-in end-of-day wipe of the ApexVoid bot's own DM with the owner
  (`DELIVERY_OWNER_DM_DAILY_WIPE_ENABLED`, default off): at each local
  trade-day rollover, deletes every message sent since the previous wipe
  in that DM — both the bot's own sends and the owner's own typed
  commands. Scope is only the ApexVoid bot's DM; the scanner/algo bot's
  own DM (autonomous root cards, `/1r` cards) is untouched. New
  `app/bot/owner_dm_journal.py`: a `bot.session` request middleware
  journals every outgoing message (the single choke point every
  Telegram API call the bot makes passes through, since `msg.answer(...)`
  and `send_with_retry` share no other call site), a `dp.message` outer
  middleware journals the owner's own incoming messages, and a new
  `owner_dm_daily_wipe_loop` (registered like the other daily loops in
  `main.py`) sweeps and clears the just-completed day's journal at each
  local midnight. New `delivery.telegram.owner_dm_daily_wipe_enabled`
  config field.
- Turned the owner DM daily wipe above on for production: `config/apexvoid.yml`
  now sets `delivery.telegram.owner_dm_daily_wipe_enabled: true` (owner
  request). The Python schema default stays `false` as a safe fallback;
  this is a plain config value change, synced to `ansible-library`'s
  `apexvoid_trading_bot_config.yml` mirror in the same change per this
  repo's mirror-sync requirement (`docs/deployment.md § Production Ansible`).

### Changed
- FX equity-table sizing now ramps from 0.15 base lots at $2k to 0.20 at
  $3k and then to 0.30 at $5k. With the FX fixed-RR 1.5x multiplier, this
  removes the prior $3k jump from 0.23 to 0.38 lots; it is now 0.30 on both
  sides of that boundary. XAU and all FX stop envelopes are unchanged.
- Set the default impulse-pullback session preference to `all`; session time
  no longer reduces quality or restricts discovery for this archetype.
- Scalping structure is now explicitly `M5 setup -> M1 confirmation` while
  the runtime remains M1-event-driven. Range Sweep, Impulse Pullback, and
  Breakout Retest keep independent detectors and geometry; session windows
  contribute soft quality only and no longer hard-block a valid setup.
- Trendline's ATR band is now an M5 interaction area, never an automatic
  entry zone. A V2 reclaim must receive a fresh post-interaction M1 trigger;
  chop requires stronger independent validation and HTF alignment rather than
  globally disabling the strategy. `analysis.trendlines.version` provides a
  reversible V1/V2 rollout, with optional V1 metrics-only shadow evaluation.
- FX autonomous execution now uses one best entry: a single market fill when
  price is inside the approved zone, or one proximal resting limit while it
  approaches. EURUSD, GBPUSD, GBPJPY, and USDJPY no longer emit an XAU-style
  shallow/deep entry ladder; the optional reaction RISK leg remains XAU-only.
- Retired the "HFS" product name in favor of "scalping" everywhere it was
  still live naming: docs prose, Python identifiers/log fields/test names,
  C# identifiers/test fixture ids, and the shared `market_buy_hfs_chase`
  TradePlan V8 contract fixture (renamed to `market_buy_scalp_chase` in
  `contracts/autotrade/trade-plan-v8.json` and both the Python and C#
  contract tests that reference it by name). The M1 scalping feature
  itself is unchanged and still fully live - this is a naming-only sweep.
  Left untouched on purpose: legacy `"HFS ..."` display-name aliases in
  `strategy_names.py` and matching strategy-key aliases in
  `mad_phase.py`/`mad_replay.py`/`replay_lab.py` (real historic data may
  still carry the old label), and comments/docstrings citing a specific
  past incident by the name it had at the time (e.g. "Aug 20 HFS gold
  dig", "2026-08-06 HFS fill") - CHANGELOG history is likewise untouched.
- Structural reactions (Key Level, Zone Reaction, Trendline, Session
  Level) now feed a real liquidity extreme into protective stop
  planning: a genuine, non-induced grade A/B sweep-reclaim
  (`CONFIRM_SWEEP_RECLAIM`) sets `sweep_extreme_price` on the match,
  which `evaluate_execution_policy` now falls back to when there's no
  M1 trigger wick - widening the stop past the real liquidity extreme
  instead of just the zone edge (never narrower; fails closed via the
  existing `stop_exceeds_envelope_after_wick` guard). Also stops scoring
  an induced (stop-hunt-bait) grade-A grab the same as a genuine one -
  `Grab.inducement` was computed and never read before this.
- XAU auto algo now runs the same risk/target shape as manual /algo. Entry
  price selection (`execution_route.risk_targeted_entry_price`, XAU only,
  behind `execution.reaction.risk_targeted_entry_enabled`, default on) picks
  the entry within the detected zone/room so entry-to-stop risk lands near
  the 50 pip floor, instead of a pure zone-edge/midpoint pick with zero risk
  awareness — best-effort when the zone's own span can't reach the target.
  The stop envelope cap (`xau_fixed_2r_v1` pack `stop_envelope.max_pips`)
  drops from 100 to 60, so structural stops now clamp to the same
  `[50, 60]` band manual /algo defaults to. The auto XAU fixed-RR target
  ladder (`xau_fixed_2r_v1` `targeting`) changes from `0.5R/1R/2R/3R` to
  manual /algo's own default `1R/2R/3R/4R`
  (`parsing.MANUAL_ALGO_DEFAULT_TARGET_R_MULTIPLES`), `reward_risk` 3.0→4.0,
  breakeven now follows 1R instead of 0.5R; close ratios stay
  `40/20/20/20`. FX (`fx_fixed_2r_v1`) is untouched.
- The scalp root/forming card now shows an R level for every TP
  (`StrategyMatch.scalp_target_r_multiples`, new field) instead of a bare
  pip offset — `technique_fixed_rr_targeting` always returns `None` for
  M1 scalp strategies by design (scalp keeps its own 1R/2R book,
  independent of the instrument's fixed_rr ladder), so the root card's
  R-display logic previously had nothing to fall back to. Computed by
  `app.scalping.publish._scalp_target_r_multiples` as
  `targets_pips[i] / stop_pips`, using the exact same stop distance the
  ladder itself was built from — never re-derived from the card's own
  displayed prices (a zone edge is a cosmetic pip-offset reference only,
  a different basis, per the docstring precedent from the 2026-09-07
  GBPJPY "+10R" bug).
- Manual /algo leg ladder: split the group's two risk-facing figures apart
  again. `GroupWorstCase` (the advertised SL risk shown when legs are
  placed) now sums only the original 2-leg Shallow/Deep ladder's own
  volume × stop distance, excluding the fixed-size risk/trade-off leg
  (`ManualAlgoRiskLegPrice`) entirely — that leg's deliberately short
  distance to the shared stop was understating nothing before, but the
  owner wants the headline risk figure to describe only the ladder they
  actually typed. `GroupDeepestEntryPrice` (the archived pips/R
  denominator, read by `pips_format.legs_achieved_entry_price` on the
  Python side) now only includes the risk leg for a genuine take-profit /
  "TP archived level" event — the archived result there must reflect the
  real deepest fill reached, risk leg included. Every risk calculation
  (`GroupWorstCase`, and any close where no target was actually achieved —
  an owner-initiated `/trade_close`/`/auto_close_all`, or a plain SL
  stop-out) keeps the risk leg excluded, scoped to the original ladder
  only. Refines the 2026-09-14 (signal 341) exclusion rather than a flat
  reversal of it.
- Key Level structural repair Phase 2: the scanner's primary actionability
  gate and the TradePlan-time room/containment recheck now source their
  opposing-structure pool from `StructuralBarrierBook` (multi-timeframe
  M5/M15/H1, same-side merged, cross-side reconciled) instead of an
  unreconciled single-timeframe (M15-only) zone read - restores the two
  pooling operations the 2026-09-07 Market Map purge dropped, for every
  strategy, not just Key Level. The fixed-RR ladder (XAU/FX technique
  trades) also gets a real opposing-wall room cap again - deleted
  outright by PR #499, after which every call site passed
  `available_target_room_pips=None`. Gated by a new
  `actionability.target_room.structural_barrier_book_enabled` flag
  (default on) that reverts both to exactly pre-wiring behavior if
  disabled - no redeploy needed to roll back. Also fixes a telemetry bug
  (`opposing_zone_present` could only ever be `True`/`None`, never
  `False`, collapsing "no opposing zone found" and "never evaluated"
  into the same NULL - confirmed live, 9/10 Key Level fills since PR
  #523 deployed were NULL).
- `StructuralBarrierBook` also restores `_attach_confluence`'s one
  effect that ever reached a trading decision: a barrier overlapping a
  same-side key level, session level, or unbroken trendline now gets its
  score bumped to the stronger of the two (never its tier - traced
  through the old code and confirmed a level/trendline can never itself
  promote a real zone's tier). That score only matters as a tie-break in
  cross-side reconciliation. Investigated restoring the old round-number/
  revisit/swept backfill (`_fill_side`) too, but traced it to a
  display-only code path in the old `market_map.py` (fed the Telegram
  card's shown zones, never `MarketMap.actionable_entries`, the field
  the room-check gate actually reads) - not implemented, since there was
  nothing here that ever affected a trading decision.
- FX sessions are now pair-native quality context, never time-of-day hard
  gates: EURUSD/GBPUSD focus London+NY, GBPJPY focuses London, and USDJPY
  focuses Tokyo+NY. Focus hours score 2 (good); all other hours score 1
  (selective), where these FX pairs require three-confluence strategy evidence.
  XAU keeps the policy disabled. Mirrored in Ansible deployment config.
- Dropped the "Reaction" suffix from the 3 live strategy names that still
  had it: "Key Level Reaction" → "Key Level", "Session Level Reaction" →
  "Session Level", "Trendline Reaction" → "Trendline"
  (`app/autotrade/strategy_names.py`, the shared naming contract every
  detector/card/config comparison reads from). The old names remain
  resolvable as aliases (`resolve_strategy("Key Level Reaction")` still
  works) so historical Redis/Postgres records and anything still typing
  the old form keep working. Retired legacy names ("Demand Zone
  Reaction", "Zone Reaction", "Mapped Zone Reaction", etc. — kept only
  to parse old records, emitted by no current detector) and the
  "_reaction" suffix on internal detector IDs / config environment
  variables (a separate, unrelated naming scheme) are untouched.
- Manual `/algo` entries simplified from a 3-leg 70/20/10 Shallow/Mid/Deep
  ladder to a plain 2-leg 80/20 ladder (Shallow/Deep), matching the auto
  algo's own zone-scale entry shape. A separate, fixed-size risk leg
  (0.05 lots, or 0.02 below $1k live equity) now rests 10 pips from the
  stop, on the entry side — not a share of the sized ladder volume, so
  account size never grows it. If price nearly invalidates the setup
  before reversing, this leg still catches a much deeper/better fill
  than Shallow or Deep ever would; if it keeps going instead, the small
  fixed size caps the extra loss to roughly the cost of that one leg.
  If the whole group fills, the risk leg is simply the deepest/last leg
  and rides as the runner toward the final target like any other — the
  existing shallow-first target-booking walk
  (`ManualAlgoAllocateTargetPlansAcrossLegs`) already treats it that way
  with no special-casing needed. `GroupWorstCase` (the group's
  advertised max-loss risk figure) now sums each leg's own lots × its
  own distance to the shared stop instead of assuming every leg shares
  one flat stop distance, since the risk leg's distance is deliberately
  much smaller than the main ladder's.
- Technique strategies (FVG/OB/IFVG/CRT/supply_demand — "structural
  source: technique" on the card) no longer force a single-leg market
  fill regardless of their declared policy. Owner-reported: a wide
  demand-zone iFVG BUY filled at market near the top of its own 50-pip
  zone instead of scaling into it, producing a much wider effective
  stop than the zone's own low edge would have given. The single-leg-
  market restriction was a 2026-08-26 workaround for a GROUP RECOVERY
  REQUIRED false-positive (an SL'd leg's deal lookup returning Unknown
  while a sibling leg was still open) that `TradePlanRuntime`'s
  `ClassifyCloseReason`/`ExitBeyondProtectiveStop` has since fixed
  generally, not entry-type-specific — technique strategies now fall
  through to their own configured policy (limit + zone_scale for
  FVG/OB/IFVG/CRT/supply_demand), DCA-ing into the zone at
  progressively better prices when the zone is wide enough to qualify,
  falling back to a single `market_watch` entry (broker-side zone
  revalidation, not a blind immediate fill) when it isn't. Scalp
  strategies keep their own single-leg-market-only restriction
  unchanged — that one is about execution simplicity, not the fixed
  recovery bug.
- Auto algo (TradePlan V8) TP1 now closes the shallow (worse-priced) leg
  of a multi-leg entry completely before touching a deeper (better-
  priced) leg, instead of closing both pro-rata. Owner-reported: "when
  it hit TP1, it should trail to the deeper entry price like the manual
  algo, not trail to the shallow entry quickly." Pro-rata closing kept
  both legs' remaining volume in their original ratio after every
  target, so the group's weighted-fill breakeven reference stayed
  skewed toward the shallow leg even once TP1 booked. The breakeven
  reference is now recomputed from only the legs still actually open at
  that moment (`VolumePlanner.AllocateShallowFirstStepped`,
  `TradePlanRuntime.cs`) - once the shallow leg empties, the deeper
  leg's own better fill dominates, mirroring manual algo's
  `PlanGroupEconomicBreakeven`.

### Fixed
- A manual /algo ladder's deepest leg (owning only the final target ordinal
  in a shallow-first split - e.g. the fixed-size risk leg) could sit
  unmanaged for the rest of its life once price passed TP3+. Owner-reported
  live 2026-09-18 (XAU SELL 4360-63, signal 393): the leg's stop never
  moved past TP2's shared "shallow entry" level even though price reached
  TP3, and `AutoTradeEngine.cs`'s `NotifySkippedManualTargetsAsync` catch-up
  - meant exactly for legs that don't own an ordinal - was gated by whether
  some OTHER *currently-tracked* sibling owned that ordinal, recomputed
  fresh from `_states` every poll. Two compounding bugs: (1) that gate
  wrongly suppressed the leg's own catch-up trail even while siblings were
  still alive and genuinely owned the ordinal for real (TP1/TP2 have
  dedicated group-wide stop sweeps that cover every leg regardless of
  ownership; TP3+ has no such sweep, only this catch-up), and (2) once a
  sibling closed and left `_states`, the ordinals it owned silently
  vanished from the aggregate, producing a stale, misleading, one-shot,
  NOW-price-only catch-up that could only catch whichever ordinal still
  happened to read "reached" at that instant - permanently missing the
  rest. Fixed by bounding/gating the catch-up on the leg's own target
  ordinals (so it always evaluates and trails every ordinal it doesn't
  itself own, immediately as price reaches it) and separately tracking
  ordinal ownership in a monotonic per-group accumulator
  (`_groupTargetOrdinalsSeen`) that survives a sibling leaving `_states`,
  used only to suppress a duplicate Telegram message for an ordinal a
  sibling already booked for real - never to suppress the stop trail
  itself.
- Trendline no longer refits an A-C line and retroactively counts B as a
  confirming touch. A close-through invalidates the line, while reclaimed
  wick probes are measured separately instead of being treated as equivalent
  failures.
- The reaction RISK leg (PR #554) is now gated to XAU only. Its fixed
  0.05/0.02-lot sizing was tuned against XAU's own pip value; applying
  the same fixed lots to an FX pair is a materially different risk —
  reproduced live on a USDJPY CRT trade this morning that got a RISK
  leg it should never have had. Also fixed the break-even trigger
  (`ManageOpenPositionsAsync`) still reading the raw, unfiltered
  `GroupWeightedFillPrice`/open-legs blend when deciding the BE stop —
  if the RISK leg's own fill is the only leg still open once earlier
  targets book (shallow-first TP closing drains it last), the BE
  reference now falls back to the non-RISK blend instead of the RISK
  leg's own deliberately-worse fill, mirroring the exclusion
  `SignedExitPips` already applies to the loss-pips reference.
  Uncovered along the way: `TradePlanOwnership.TryNormalizeLegId` never
  recognized the literal `"RISK"` leg token, so a filled RISK leg's
  broker position could never actually be adopted by
  `ReconcileSubmittedLegsAsync` — the leg stayed `Pending` forever and
  the orphan-pending-order path would eventually mislabel a real,
  broker-protected fill as `Cancelled`. Fixed by recognizing `"RISK"` as
  a valid leg id there too.
- `execution_route.py`'s zone-scale routing (`market_with_limit_scale` for
  Key Level/Session Level/Trendline, and the classic zone_scale ladder for
  Demand/Supply/CRT/FVG/iFVG/OB) was silently discarding the already-
  computed better entry price for the second/deeper leg — the XAU
  risk-targeted price, or the zone's own structural near edge for every
  other instrument — and re-anchoring it to the live quote instead,
  whenever price was already inside the zone at confirmation (the normal
  case for a reaction/technique zone). Since the group stop is fixed
  regardless of entry price, entry price was the only lever controlling
  risk on these trades. Reproduced live 2026-09-17 on both XAU (Key Level
  SELL, `v8:9768e2b1…`) and USDJPY (CRT SELL, `v8:4faf9fb1…`, stopped out
  −10p; an entry near the zone's own better edge would have cost ~3p for
  the identical wrong call). The first leg keeps tracking the live quote
  (still needs to be immediately fillable); only the second/deeper leg
  now anchors off the true structural price. See
  `ENTRY_LOGIC_REVIEW_2026-09-17.md`.
- Scalp volume silently re-inflated to 1.5× table lots despite PR #486's
  "scalp books the same flat equity-table lot as any other trade" fix.
  `risk_multiplier_for_tier`'s scalp branch still returned
  `range_max_risk_multiplier` (1.5) - inert under the OLD `risk` sizing
  mode (the C# executor's `RiskLots` path never read `RiskMultiplier`
  at all), but PR #486 switched scalp's default sizing_mode to
  `equity_table`, whose `EquityTableLots` path DOES read it -
  `tableLots × 1.5`. Now returns `1.0` unconditionally, matching every
  other equity-table-sized trade; the paired stop-envelope shrink that
  existed only to hold dollar risk flat against the inflated volume is
  now correctly a no-op too.

### Removed
- The provisional "⏳ Position closed at broker — confirming exit price..."
  ping (PR #563, shipped the day before) — owner-reported it spammed the
  VIP channel 2-3 times for a single close, since a manual /algo signal's
  legs share one stop-loss and commonly all disappear from the broker in
  the same `AutoTradeEngine.cs` reconcile pass (one `position_closing`
  event per leg, all resolving to the same signal). A per-signal dedup
  guard fixed the spam, but the owner's call once shown it working was to
  drop the ping entirely rather than send it even once — `manual_execution.py`
  no longer handles `position_closing` at all; it falls through to the
  same silent no-op path as any other event type this loop doesn't
  recognize. `AutoTradeEngine.cs` still publishes the event (harmless,
  never mapped to any lifecycle state) in case a different notification
  shape is wanted later.
- Stopped the automatic Market Map owner Telegram digest
  (`market_map_scan_loop`, previously spawned unconditionally at
  startup) — owner-reported it was still sending after the trading-
  decision purge stages. `/trade_map` (on-demand) is unaffected.
- Market Map as the data source for the scanner's primary actionability
  gate (Stage 4 of the owner-directed purge). `resolve_actionability`
  (called from `scanner.py`'s main per-cycle loop — the actual gate that
  decides which detected setups are actionable, not just TradePlan's own
  secondary re-check from Stage 3) now reads the scanner's own
  multi-timeframe-scored M15 zone data (`analysis.per_tf["M15"].zones`)
  instead of `market_map.actionable_entries`, via the `zone_opposing_entries`
  adapter shared with Stage 3's worker.py migration (now living in
  `structural_target_room.py`). Tier is derived with the same formula
  `build_map` itself uses (`"major" if htf and (fresh or score >=
  major_score) else "zone"`, keyed off the zone's own `score_reasons`/
  `touches`/`score`) so a genuinely major wall still hard-blocks exactly
  as before — this was caught and fixed after an initial version that
  always assigned "zone" tier silently dropped two real hard-block cases
  in `test_scanner_actionability.py`.
- `worker.py`'s remaining Market Map consumers: the overlap-thesis veto
  (`_resolve_overlap_thesis`), the confluence-claim resolver
  (`_resolve_match_confluence_claim_id`), and the map-self-contradiction
  telemetry counter (`_has_overlapping_zones`) all now read `htf_zones`
  instead of `market_map`/`cached_market_map`. The `market_map` parameter
  is gone from `_publish_trade_plan_v8` entirely, and the dead
  `_overlapping_zone_conflict_reason` (superseded by
  `_resolve_overlap_thesis`, never called outside its own tests) is
  deleted.
- `map_strategy.py`'s fully-dead nearest-actionable-zone selection tree
  (`evaluate_market_map_strategy`, `_select_reaction`/
  `_select_reaction_detailed`, `ActionableMapEntry`,
  `MarketMapStrategyDecision`, and their exclusive helpers) — its `.match`
  result was already confirmed dead in Stage 1; the selection function
  itself turned out to have zero production callers either. Deleted
  `tests/test_auto_map_strategy.py` (734 lines, 21 tests, all exercising
  only this dead tree) and the 4 tests in
  `test_map_reaction_range_retirement.py` that exercised it too.
  `_reaction_in_lookback`/`_touches`/`_rejects` (still used by `worker.py`'s
  overlap-thesis guard and `scale_context.py`) are untouched.
- Market Map as the data source for the entry-containment hard block
  (Stage 3 of the owner-directed purge — "these technique calculate swing
  right? so we can migrate to scanner, detector and clean").
  `evaluate_structural_target_room`'s `opposing_entry_overlap` /
  `opposing_entry_contained` / `opposing_major_no_room` reject reasons now
  read opposing structure from `htf_zones` (the same technique-native
  displacement/supply-demand zone scan `_opposing_barrier_decision`
  already used, computed fresh from OHLC frames every M1 cycle) instead of
  `cached_market_map.actionable_entries`. A new `_zone_opposing_entries`
  adapter in `worker.py` converts `Zone` objects into the minimal shape
  the room check duck-types on (`side`/`lo`/`hi`/`tier`/`tags`/
  `contains_price`), always tagged `"zone"` tier to match the treatment
  Market Map's own `"zone"` tier already got. `market_map` itself is not
  removed yet — it still feeds the unrelated confluence-claim resolution
  and demand/supply overlap-thesis veto, candidates for a later stage.
- Market Map's "major tier" opposing-wall room cap on the fixed_rr ladder
  (Stage 2 of the owner-directed purge). `_fixed_rr_adaptive_room_pips`
  and `_technique_swing_room_pips` are gone — the fixed_rr ladder is no
  longer capped by any external opposing-structure scan; it's sized
  entirely from the technique's own configured R-multiples. The prior
  design let the technique's own `structure_swing` widen a major-tier
  Market Map wall but never remove it, and defaulted to unconstrained
  room whenever no major wall existed — a widen-only mechanism has
  nothing left to widen once there's no wall to widen from, so this is a
  clean no-op removal, not a narrowing: the common case (no major wall)
  behaves identically; the rare "major wall present" case now also gets
  the full ladder instead of a capped one. Deleted
  `tests/test_fixed_rr_adaptive_room.py` (180 lines, 13 tests) — its
  entire subject no longer exists.
- Market Map's candidate-generation role in `worker.py` (Stage 1 of a
  broader owner-directed purge — "we work on technique zone not
  calculate opposing zone blindly"). `evaluate_market_map_strategy`'s
  `.match` has been confirmed dead in production (a prior cutover already
  stopped it promoting any zone to a trade candidate; zero occurrences of
  "Market Map" as a live strategy name in production funnel telemetry).
  The call, its telemetry write (`auto_trade:map_strategy:actionable:*`,
  never read back anywhere), the disabled `market_map_guard_enabled`
  variable (computed but never used), and the status-payload debug fields
  it fed are all removed. `structural_target_room.py`'s opposing-zone room
  check (the "major tier" wall, already being superseded by technique-
  native `structure_swing` math per #493/#494) and Market Map's own
  data-collection pipeline are untouched — later stages.

### Changed
- Auto-algo root card TP lines now show an R-multiple ("+1R", "+1.5R")
  instead of a raw pip count ("+21") — a bare pip figure reads as
  meaningless without the stop distance next to it, especially now that
  XAU's ladder is no longer uniformly 1R/2R across levels. Read straight
  from the instrument's own configured `target_r_multiples` rather than
  derived from the card's own stop/entry-zone prices — those don't share
  a basis (the stop is anchored to structure; the displayed entry-zone
  edge is only a reward-side planning reference), so a price-derived
  ratio could land far from the real R (live 2026-09-07: a GBPJPY SELL
  showed "+10R"/"+15.6R" for what was actually a uniform 1R/2R trade).
  Falls back to the previous pip-count display for non-fixed_rr matches
  or an unresolvable symbol.
- Manual `/algo` TP levels are now a bot-calculated R-multiple ladder
  (0.5R / 1R / 2R / 3R, four levels) instead of owner-typed prices or the
  pip-default ladder — owner-reported: hand-picked levels made some trades
  read as scalps. Any explicit `tp` the owner still types in algo mode is
  ignored; non-algo (`notify`) signals are unaffected. FX pairs' own
  `/algo` shorthand is a separate code path and is unaffected.
- Auto XAU (`xau_fixed_2r_v1`) now targets the same 0.5R/1R/2R/3R ladder as
  manual (`reward_risk` 2.0 → 3.0, `close_ratios` 0.5/0.5 → 0.4/0.2/0.2/0.2,
  `breakeven_after_r` 1.0 → 0.5 to follow the new, closer first target) and
  raises its structure `stop_envelope.min_pips` floor 25 → 50 (`max_pips`
  100 unchanged) — the old 25-pip floor let non-scalping structural setups
  take scalp-sized stops on an instrument that stop-hunts routinely; the
  owner's own manual XAU trades already run 60-100 pip stops through the
  same structure and hold. FX packs are unaffected; the per-policy
  `FIXED_RR_REQUIRED_TARGETING` uniformity check that previously forced
  every `fixed_rr` instrument onto one shared targeting shape is now keyed
  per policy so XAU can diverge from FX deliberately.

### Fixed
- Manual `/algo` stop trail stepped "two rungs behind" the just-booked
  target instead of one — owner-reported: an XAU BUY fully filled 3 legs
  of the ladder (TP1/TP2/TP3, up to +202 pips peak) but the stop only
  moved to TP1's price, leaving the entire TP2-to-TP3 gain unprotected.
  "Two behind" was only ever equivalent to "one behind" on the old 2-rung
  (1R/2R) ladder — TP2 has no rung two behind it, so that case was already
  special-cased to trail to TP1 (one behind). The ladder grew to 4 rungs
  (0.5R/1R/2R/3R) without updating the general step, so TP3 trailed all
  the way back to TP1 (skipping TP2 entirely) and TP4 trailed to TP2
  (skipping TP3). Now walks backward from the immediately preceding rung,
  falling further back only when that rung isn't resolvable for the
  specific leg (an adaptive/compressed plan can own a non-contiguous
  ordinal subset) — every rung now trails to the one right before it.
- `tp_booked`/`position_closed` events computed "Achieved: Npips" from the
  planned target price instead of the real close execution price, while
  the "Fill:" price shown right next to it on the same line was always the
  real one — live 2026-09-07, a USDJPY TP1 showed "Fill: 154.362" next to
  "Achieved: +10.0 pips", but 10.0 pips only reconciled against the
  154.357 *target*, not the 154.362 fill actually booked (off by 0.5
  pip). Now derives the pips from the same real execution price the Fill
  line displays; falls back to the planned target price only when no real
  exit price is available (broker-absent close reconciliation, where deal
  history itself is what's missing).
- Auto-algo root card Redis identity keys (`forming_message_key` /
  `telegram_root_message_key` / `forming_status_key`, and the canonical
  `analysis:setup:{setup_id}` record) had a 24h TTL floor that re-anchors
  from the last write, not from activation — a position that fills and
  then sees no further event for over a day (a normal weekend: fill
  Friday, market closed until Sunday night) had its mapping silently
  expire while still open. The next real event then found no card,
  posted a duplicate instead of threading onto the original, and
  orphaned the original permanently — confirmed live on a USDJPY
  position that crossed a weekend. Floors raised to 30 days on both
  sides.
- Trade-stats session breakdown (Asia/London/NY) now classifies each trade's
  hour in UTC instead of `delivery.presentation.seq_reset_tz`
  (Asia/Ho_Chi_Minh, UTC+7). `asia_start`/`london_start`/`ny_start` (22/7/13)
  are fixed UTC session-open hours; converting to ICT before comparing
  against them shifted every boundary by 7 hours, so ~83% of trades landed
  in the wrong session bucket (e.g. a real London-session trade at 08:00 UTC
  showed as ICT 15:00, which fell in the NY window). Affects the weekly
  recap, `/trade_stats`, and `/algo_status`'s scorecard — all three called
  `build_stats`/`build_stats_by_symbol` with the wrong timezone argument.
- XAU technique/reaction opposing-structure room check now uses a
  `barrier_buffer_atr` of 0.15 instead of the FX-tuned global 0.5
  (`instruments.XAU.overrides`). XAU's ATR is dollar-denominated, so the
  0.5x buffer was regularly consuming 40-115+ pips of real opposing-zone
  room — comparable to or larger than XAU's own 25-100 pip stop envelope —
  turning genuinely tradeable setups (owner's manual trades routinely run
  60-100 pip stops through the same structure) into false zero-room
  rejects before the fixed_rr ladder ever ran. FX instruments are
  unaffected; the original zero/negative-room hard-kill (2026-08-06,
  `fix/hard-kill-opposing-below-cost-room`) is unchanged.
- Manual algo now notifies and trails through middle TP levels omitted by a
  broker-volume ladder; reached-but-unbooked levels never create fake ledger
  profit or consume execution volume.
- Manual algo TP/partial-close channel cards drop the "booked X% · remaining
  Y%" figures — they described the whole group's cumulative fill, not the
  leg that just booked, and read as confusing/wrong next to the per-leg pips
  figure. Cards now just show the TP label and pips.
- Bound missing-position close reconciliation so delayed cTrader deal history
  cannot leave a filled manual ladder stuck open forever; after five minutes
  the last protective stop finalizes the state as an explicitly unconfirmed
  estimate, and a delayed history lookup for one position cannot block a
  second position from reconciling.
- Flip Zone now requires the shared key-level role authority to confirm a
  broken resistance/support for BUY/SELL, rejects unresolved or ambiguous
  anchors, and yields same-bar overlapping candidates to Key Level Reaction.
- XAU M1 Impulse Pullback now rejects unconfirmed trigger-bar extremes,
  weak displacement, non-corrective pullbacks, missing M5 references, broken
  level roles, and over-wide zones instead of manufacturing a key level from
  the trigger close. Structural stops are anchored to the selected M5 level
  or unmitigated demand/supply zone.
- Flip Zone now requires the configured consecutive breakout closes, rejects
  expired breaks, and anchors its entry band entirely on the valid side of the
  broken level. A body-width floor prevents degenerate zones; reject metrics
  expose acceptance, expiry, and anchor violations.
- Canonicalize strategy names through `app/autotrade/strategy_names.py`,
  including production HFS/manual aliases and unresolved-name telemetry.
- Retire the duplicate `Trend Pullback` detector while preserving historical
  resolution and in-flight management; demand/supply coverage remains on the
  enabled Supply Demand and Order Block technique publishers.

### Added
- Manual algo channel cards now declutter on close: every interim TP/
  reached/SL-move reply a signal accumulated during its life is deleted
  once it's fully closed, and the root card gets one summary reply instead
  — final pips plus the realized R, not a dozen scattered bubbles.
  AutoTradeEngine.cs now carries the booking leg's own `EntryPrice` on
  every take_profit/position_closed/group_result event; a multi-leg
  group's shallow/mid/deep clips fill at different prices, and both the
  reported pips and the R denominator are measured from the SAME leg that
  achieved them, not the advertised entry zone.

### Changed
- Auto-algo root card (TradePlan V8 publish/`ORDER ACTIVATED` header):
  renamed the "POSITION ACTIVATED" header to "ORDER ACTIVATED" (backward
  compatible — a card already live before this deploy is still recognized
  under the old wording); dropped the "→ Executor owns mechanical entry
  and risk enforcement." footer line; each TP now gets its own line
  instead of one ' · '-joined Targets line; and removed live price
  tracking entirely (`forming_price_track_loop`, the 5s Telegram-edit
  loop, and the "Price now (live)" line) — one more source of edit-flood
  competing with ORDER FILLED / status replies for Telegram rate limits,
  and not something the card needs to show.
- Scalp stop buffers now use true-range M1 ATR with a live-spread floor;
  M5 scalp structure is rebuilt on M5 cadence and persists compact levels,
  zones, M1 ATR, and discovery measurements for deterministic M1 decisions.
- `strategies.scalping.stop.maximum_pips`: 30 → 45. The 30-pip cap predated
  the M1-ATR stop buffer above and was never revisited after that buffer
  landed; a calm-session buffer alone now runs ~8 pips and a volatile one
  20-30+, leaving little to no room for the actual structural distance.
  `stop_exceeds_maximum` was the single largest scalp reject reason in prod
  (260 hits across all three archetypes vs 78 for every new PR-L7 semantic
  gate combined) — this was the dominant cause of low scalp throughput, not
  the new discovery-quality gates.
- `Break & Retest` and `Momentum Ride` now resolve to their registered
  `breakout_retest` and `momentum_continuation` families instead of
  `unknown`. See `docs/audits/PR-S-canonical-strategy-names.md`.

### Changed
- **XAU technique → structure fixed_rr:** Pack `xau_fixed_2r_v1` / policy
  `xau_fixed_2r_v1` — SL from structure inside a 25–100 pip envelope, TP at
  1R/1.5R/2R (25/25/50) like FX. M1 scalping unchanged via
  `technique_fixed_rr_targeting` (scalp stays 1:2/1:1 discovery). See
  `docs/runtime/multi-symbol-routing.md`.
- **MAD soft quality only:** Remove live MAD hard gate from ZoneWatch
  activation. `execution.technique.mad_hard_gate_enabled` defaults **false**
  (must stay off in prod). MAD informs entry quality / structure analysis:
  `accum` → Range Edge soft confluence; `manip` → reaction/liquidity soft
  confluence; detections stamp `mad_{phase}` when clear. `mad_hard_gate` /
  `would_gate` remain research/replay only. See `docs/scalping/MAD.md`.
- **Erase HFS product lane:** M1 engine is ``strategies.scalping`` (YAML still
  loads ``high_frequency_scalp``). Env ``SCALPING_*`` replaces ``HFS_*``
  (deprecated aliases kept). Funnel keys ``…:scalp:{archetype}``,
  ``structural_source=scalp``, ``execution.technique.scalp_require_killzone``.
  Legacy ``HFS *`` strategy labels remain accepted for open plans / history.
  Docs: ``TECHNIQUE_SCALP_REDEFINE.md``, ``SCALP_UNIFY_M1_M5.md``.

### Added
- ApexVoid **Breakout Retest** technique: M1 compression box (not M5 24-bar
  envelope), displacement break → rejection retest → hold, per-reason Redis
  ``scalp:metric:{SYM}:breakout:{reason}``, observe-only
  ``breakout_retest_continuation`` math stamp. See
  ``docs/scalping/OWN_BREAKOUT_TECHNIQUE.md``.
- Own scalp mechanism research track: design doc
  ``docs/scalping/OWN_SCALP_MECHANISM.md``; observe-only
  ``scalp_features`` + ``math_counterfactual`` stamps on all M1 discoveries;
  ``app.scalping.performance`` join (archetype × session × math_agree).
  **No hard gates** — live allow/block unchanged; gates deferred to data.

### Fixed
- Scalp **1:2** plans move SL to **BE after TP1** books (runner protected);
  previously HFS 1:2 left the original stop fixed for the full runner.
- Scalp **1:1** discoveries publish a single TP and book **full volume**
  at that target (``close_ratio=1.0``); **1:2** still splits 50/50 at 1R+2R.
- Session bootstrap owner DM shows an explicit ``Balance $…`` line (parsed
  from the ready event) and suppresses lone live-grant ⚠️ DMs during the
  same 6h cooldown window.
- Session bootstrap owner DM also absorbs startup ``warning`` events (e.g.
  live-account token grant) so restart no longer sends a separate ⚠️ message
  alongside Engine ready.
- Suppress repeat owner Telegram ``Engine ready`` / session bootstrap
  messages when cTrader reconnects — batch config/ready/capability into
  **one** DM per restart (6h cooldown).

### Removed
- **Momentum Chase Scalp** HFS archetype: discovery, ignition detector,
  ``HFS_MOMENTUM_CHASE_ENABLED`` config, and live funnel counter removed
  after production showed late chase fills with poor RR (4/4 recent live
  trades hit SL). Legacy display aliases kept for historical fill stats.

### Changed
- M1 scalp strategies drop the **HFS** display tag (`Range Sweep Scalp`,
  ``Impulse Pullback Scalp``, ``Breakout Retest Scalp``). Publish uses ``family=scalp`` /
  ``strategy_mode=scalp_m1``; legacy ``HFS *`` / ``hfs`` / ``hfs_scalp`` still
  accepted. Shared ``unified_context`` loads M1+M5 windows for the M1 loop.
  See ``docs/scalping/SCALP_UNIFY_M1_M5.md``.
- Single redefine of technique + HFS: MAD no longer ranks/gates scalping —
  only ``accum`` soft-favors **Range Edge Scalp**. HFS Impulse enabled by
  default without ``require_sweep_body``; momentum ignition default bars 2;
  stale armed HFS contexts prune from ``scalp:active``; scanner MAD refresh
  no longer crashes on DataFrame ``or``. See
  ``docs/scalping/TECHNIQUE_HFS_REDEFINE.md`` and ``docs/scalping/MAD.md``.

### Added
- MAD-2 observe-only replay expectancy: phase × session × strategy table and
  Range/Impulse baselines via ``app.scalping.mad_replay`` (stamped phase only;
  ``mad_hard_gate`` counterfactual; holdout never used for tuning). No live
  hard block. See ``docs/scalping/MAD.md``.
- Agent rules at ``.agents/AGENTS.md`` (CI hands-off, allowlisted smoke only).

### Fixed
- V8 ``market_with_limit_scale`` no longer raises ``GROUP RECOVERY REQUIRED
  unknown close on L1`` when L1 hits SL, the deal-list lookup returns
  Unknown, and L2 is still open. Live quote on/past the protective stop
  promotes the vanished leg to SL (booking the stop, not the wick) and keeps
  managing remaining legs. Ambiguous partial unknowns finalize as
  manual/external instead of freezing ``IsManagingStage``. Dig 2026-08-26
  HFS Range Sweep ``v8:a80bf164…``.

### Added
- MAD-1 continuous A/M/D feature scores and observe-only ``would_gate`` previews
  on ``mad:phase:*`` and ``scalp:last_math_shadow:*`` (``features``, ``would_gate``,
  ``measured.mad_gates``). No live hard block — teaches MAD-4 gates from demo.
  Building Asia (unsealed) labels ``accum`` up to 24 ATR range quality.
  See ``docs/scalping/MAD.md``.
- MAD-0+ shared live telemetry: Asia session high/low seal + phase classifier
  (``accum`` / ``manip`` / ``expand`` / ``unclear``) for **technique scanner and
  HFS**. Redis ``mad:phase:*`` / ``mad:asia_range:*``; soft affinity boosts
  range scalping on accumulation and impulse families on expand/manip.
  No hard allow/block change. See ``docs/scalping/MAD.md``.

### Fixed
- Allowlisted ``test_hfs_scalp_publishes_inside_opposing_structure`` fixture:
  structure swing / wick now fit the HFS room-synced stop envelope so CI
  no longer fails every PR on ``stop_exceeds_envelope_*`` (master was already
  red). Test intent unchanged — opposing HTF bypass only.

- HFS Impulse Pullback and Momentum Chase enabled for **London/NY killzones**.
  Asia still gets Range Sweep / Breakout Retest only (code excludes Impulse/
  Momentum from the Asia permit list).
- HFS math shadow records in **live** observe-only (Redis ``scalp:last_math_shadow:*``
  + per-opp ``measured.math_liquidity_sweep``). Does not change allow/block;
  ``ControlledLivePolicy.enabled`` stays false so ``would_execute`` remains false.
- HFS Asia session permitted again for enabled archetypes (Range Sweep /
  Breakout Retest). Killzone choke still applies outside Asia; rollover stays
  empty. Impulse/Momentum remain off via archetype flags. Owner: Asia still
  prints usable XAU momentum.
- HFS stop envelope: TradePlan now uses ``strategies.high_frequency_scalp.stop``
  (max **30** pips) for HFS strategies instead of the XAU reaction 40–60 band.
  Publish clamps ``structure_swing`` to the discovery stop and books a 1R/2R
  ladder from that stop. Dig 2026-08-25: Range Sweep ledger stops were 24–62
  while HFS max was ignored.
- HFS Breakout Retest: widen break scan (default 8 M1 bars), floor retest
  lookback at 4, and require only close-beyond-level for the hold (drop
  same-color body). Prod funnel had zero breakout_retest discoveries.
- GBPJPY Key Level Reaction quality (still enabled): require killzone,
  explicit support/resistance role, HTF alignment, grade A, and
  ``minimum_key_touches: 3`` via instrument overrides. Dig 2026-08-25
  showed Key Level alone was 0/4 (−118 pips); other setups were ~flat.
- USDJPY defended-level guard is direction-aware: hard-block **BUY** only
  within 30 pips of 160; **SELL** near the ceiling is allowed (aligned with
  intervention). The prior symmetric 100-pip band zeroed the book (0
  publishes / 110+ activations at ~159.4).
- Docs: refreshed ``docs/deployment.md`` for current compose boot order,
  local vs Ansible shapes, host dirs, manifest authority, multi-symbol
  smoke checks, and technique-pack defaults aligned with
  ``config/apexvoid.yml``.
- Docs: refreshed overview-linked pages for multi-symbol reality, added
  ``docs/README.md`` index, brought ``schema.sql`` / bot-commands in line with
  ``store.init_db`` (charts, auto-trade ledger, ``/trade_modify``). Completed
  P0/migration/phase ledgers moved under ``docs/history/`` and
  ``docs/configuration/history/``.
- Algo-bot INFO logs no longer heartbeat on expected wait/reject loops
  (outside killzone, cutover waiting, scanner card suppress, allowed
  structural-room dumps, idle scalp M1 cycles). Repeating killzone /
  hard-block notices throttle to once per 5 minutes; reaction funnel
  snapshots once per 15 minutes. Set ``LOG_LEVEL=DEBUG`` for full detail.
- TradePlan V8 now carries an explicit immediate `market` entry for a
  confirmed, in-budget HFS trade-direction chase. Ordinary in-zone market
  routes retain broker-side `market_watch` zone revalidation.
- Autonomous two-leg XAU and FX entries now allocate 80% to the
  shallow/live-proximal leg and 20% to the deep/distal limit leg. Manual algo
  entry sizing is unchanged.
- Autonomous FX now treats sweep/body confirmation as a preference after a
  fresh, directionally valid M1 trigger instead of a hard rejection. Fixed-RR
  plans still prefer the configured 2R partial ladder; when clean opposing
  room cannot hold 2R but can hold 1R, execution publishes one 1R target that
  closes 100% with no trailing. Room below 1R remains a terminal rejection.
- Manual ``/algo`` multi-leg ladders now reserve one broker-minimum shallow
  slice for the owner's final target. TP1 uses group-economic break-even,
  TP2 protects every surviving clip at the actual shallow entry, and TP3
  advances the runner to TP1. This applies whether only Shallow filled or
  Mid/Deep also filled; autonomous algo execution is unchanged.
- JPY reaction sessions now cover Japanese open through London morning
  (``tokyo_london`` → ``0-11`` UTC, ``tokyo_london_ny`` → ``0-11,13-16``).
  The prior ``0-3`` Tokyo slice left mid-Tokyo (03–07 UTC / JST afternoon)
  dead for GBPJPY/USDJPY, so those books looked London/NY-shaped despite
  local JPY liquidity. EURUSD/GBPUSD stay ``london_ny``.
- CRT technique entry now clips to a proximal reclaim band (same default
  width contract as FVG / ``price_scale.fvg_entry_max_width_price``) while
  keeping the full H1 candle as structural stop bounds. Discovery prefers
  closed H1 candles (``h1_lookback_bars``, default 3) instead of the forming
  bar. Live dig: full-H1 CRT zones hit ``zone_too_wide`` /
  ``stop_exceeds_envelope_furthest_leg`` and never published.

### Fixed
- HFS full-market chase plans no longer become `market_watch` orders against
  an abandoned structural zone. Production replays showed valid Range Sweep
  setups either failing stop validation or expiring unfilled while price
  continued through both targets.
- Autonomous terminal events no longer promote a merely touched/deferred TP
  into a booked TP when the position later closes at its stop. Broker lookup
  timeouts now classify a live fallback fill near the protective stop as SL,
  and Telegram/stats reject contradictory archived-TP loss events.
- ``/trade_modify XAU #N lo-hi`` now shifts SL by the signal's existing
  shallow-entry risk distance when no explicit SL is supplied. Broker cancel
  now removes every pending shallow/mid/deep leg, including old revisions,
  before one confirmation re-arms the modified ladder.
- Manual /algo SL accounting no longer journals the post-stop sweep when the
  broker deal window misses the fill. Live 2026-08-25 XAU ``#5`` (BUY
  4632–4635 / SL 4629) closed ``reason unconfirmed`` at live bid ``4622.08``
  and booked ``-109`` against a 60-pip stop. Unknown closes with no recovered
  deal price now promote to SL/TP and book the protective stop when the live
  quote sits on or beyond that stop.
- Bare-zone ``/trade_modify [SYMBOL] #N lo-hi`` also shifts TP levels by the
  same entry delta (preserving R-multiples). Live dig: SL auto-moved with the
  new zone while TPs stayed on the old ladder.
- ``/trade_modify [SYMBOL] #N lo-hi`` no longer hits Usage when only the
  entry zone changes. ``_seq_token`` required the whole remainder to be
  digits, so ``#14 4636-33`` never resolved the daily seq even though
  bare-zone body parsing (``#394``) was already correct. Seq now reads
  only the leading ``#N`` / ``N`` token; usage/help show the short forms.
- HFS / scalp chase entries no longer book a five-clip micro-grid into the
  abandoned zone. Live 2026-08-21 HFS Range Sweep SELL filled only L1
  (``0.04``) while L2–L5 rested above market and were cancelled ``before_tp``,
  leaving most of the intended size off the winning move. Trade-direction
  chase (SELL below zone / BUY above zone) now resolves to a full market
  order; in-zone scalps keep the equal-clip grid.
- FX Telegram root cards no longer collapse every price to two decimals
  (live 2026-08-21 GBPUSD showed ``1.36`` for price/zone/key/stop while the
  fill was ``1.36447``). Trade-area formatting, stop patches, and live Price
  now refresh use per-instrument digits; FX live ``min_move`` is one pip
  instead of the XAU ``0.5`` threshold that froze FX cards. Detector reason
  price notes also stop forcing ``.2f``.
- Autonomous FX ``fixed_rr`` reaction now stamps pack volume
  (``manual.risk_multiplier`` / ``fx_volume_multiplier``, default ``1.5``)
  onto ``effective_risk_multiplier`` so equity-table lots match manual /algo
  FX (e.g. ``0.12`` → ``0.18``). Live 2026-08-21 GBPJPY Key Level filled at
  raw ``0.12`` because auto ignored the pack scale. Stop envelopes stay at
  1× (volume-only boost); scalp keeps ``range_max`` without stacking 1.5×.
- V8 publish always releases thesis/zone claims on failure — catch
  ``TradePlanError`` and unexpected exceptions in ``_publish_trade_plan_v8``
  (and convert validate failures in the builder to ``TradePlanBuildRejected``).
  Live 2026-08-20: an uncaught ``SELL targets must all be below the entry zone``
  left ``analysis:active_thesis:XAU:1681edb5…`` orphaned and blocked later HFS
  with ``thesis_already_owned``.
- Same-direction stack sizing collapses multi-leg routes
  (including ``market_with_limit_scale``) to ``single_limit`` at the planned
  entry instead of ``market_watch`` over the full zone, so short HFS SELL
  targets stay on the correct side of the order price under a 60% stack add.
- HFS / range-scalp V8 execution eligibility now treats trade-direction chase
  within ``maximum_chase_pips`` as immediately executable (same contract as
  HFS activation), instead of parking chase quotes as
  ``waiting_retest_entry_zone``.
- XAU manual `/algo` ladders now retain one shallow-entry initial-risk
  contract across all shallow/mid/deep legs. Simultaneous broker-side closure
  reconciles the full group's volume-weighted realised pips instead of losing
  earlier sibling legs and reporting only the final deep leg.
- Added an incident-scoped, dry-run-first repair for manual signals #101/#104;
  corrected ledger rows carry a durable source marker so a generic Redis stats
  replay cannot restore the bad deep-leg result or per-fill stop distances.
- After manual-ladder TP1, booked profit now funds one shared group-economic
  stop for every remaining clip. The stop guarantees the configured positive
  whole-group buffer without bunching each leg at its own break-even; TP2
  advances filled multi-leg groups to the owner's absolute TP1, while the
  shallow-only runner follows the later progression documented above.
- Multi-symbol ZoneWatch processing no longer rebuilds the complete effective
  instrument/catalog projection for every OHLC price. Effective instrument
  contexts are cached per immutable runtime (with safe copy invalidation and
  ambiguity checks), removing the production hot path that pinned the bot at
  ~100% CPU and delayed owner commands by 72-79 seconds.
- ZoneWatch active membership now has backward-compatible per-symbol Redis
  indexes instead of loading and JSON-decoding every symbol's watch list on
  each quote. Active V6/V8 exposure payloads use batched ``MGET``, and
  ``/algo_status`` counts the maintained active-position set instead of
  scanning the full Redis keyspace.
- cTrader startup/periodic reconciliation now fetches one account snapshot
  and partitions it across every bound instrument. Manual/legacy FX fills are
  adopted and managed with their own symbol/pip/lot metadata; unknown symbols
  remain unmanaged instead of silently falling back to the XAU session.
- TradePlan submitted-leg reconciliation and open-position management share
  one fresh broker snapshot within an active symbol poll, while idle symbols
  do not request account snapshots. Snapshot reuse deliberately stops at the
  symbol boundary so a later symbol never observes pre-mutation broker state.
- Manual signals without an explicit setup tag always default to
  ``key-level`` (``/scalp`` or an explicit tag still win). SL/TP form does
  not leave trades untagged; candidate payload uses ``key-level`` instead
  of opaque ``Manual Algo``.
- HFS scalping's M1 cycle (``process_m1_bar``) called ``build_micro_structure``
  and ``discover_all`` (pandas/CPU-heavy) directly on the shared event loop —
  unlike ``_ensure_context`` right next to them, already correctly offloaded
  via ``asyncio.to_thread``. Fires on every M1 bar close for every HFS-enabled
  symbol (once a minute, all symbols' bars closing in sync); production logs
  showed individual cycles taking 14-38 seconds, a real, frequent contributor
  to the bot feeling slow to respond. Now offloaded the same way.
- ``get_current_market_map`` called ``build_map`` (pandas/CPU-heavy)
  synchronously inline instead of via ``asyncio.to_thread``, unlike the
  scanner's own hot path which already offloads the same function after a
  documented prod incident (2026-08-12: inline calls blocked Telegram
  handling for 5-6s). This call site is reached every 60s by the market-map
  scan loop and directly by the ``/trade_map`` command, both on the one
  shared event loop — now offloaded the same way.
- The hourly owner Market Map digest only posted when the map was judged
  materially changed, but marked the hour's bucket done either way — on a
  quiet market it could go silent for multiple consecutive hours instead of
  reliably delivering once an hour. Now posts once per bucket unconditionally.

### Changed
- XAU manual `/algo` books 40% of group volume at TP1 by default. Manual entry
  mode, algo capability, shallow risk reference, size multiplier, and TP1
  fraction are now explicit per-instrument configuration rather than inferred
  from autonomous target mode.
- Closed bars now use one ordered worker/OHLC cache per symbol, allowing
  different instruments to progress concurrently without corrupting shared
  cache state. Spot ZoneWatch wakes similarly run once per symbol and
  coalesce obsolete intermediate notifications because evaluation reads the
  latest Redis quote.
- ``entry activation waiting outside_reaction_publish_window`` (zone-watch
  spot-tick re-evaluation) is logged at DEBUG instead of INFO. The spot loop
  re-checks every still-pending zone-watch record on every tick
  (``spot_min_interval_s=3.00``), and the reaction-publish window can stay
  closed for hours outside session hours — this one line alone was 97.9% of
  a full day's production log (109,821 of 112,212 lines, 2026-08-20),
  drowning out everything else. The decision is still recorded via
  ``_record_policy_telemetry`` regardless of log level, so no observability
  is lost.
- FX instrument declarations in ``config/apexvoid.yml`` now use the
  ``instrument_packs`` mechanism (already implemented, previously unused —
  every live pair was a full ~65-line block instead of a `pack:` reference).
  EURUSD/GBPUSD declare ``pack: fx_usd_major_v1``; GBPJPY/USDJPY declare a
  new ``fx_jpy_cross_v1`` pack (shared pip/digits/price-scale/targeting
  scaffolding, `stop_envelope`/`policy`/`analysis.zones`/`close_ratios`
  stay per-pair since they genuinely differ). Each pair now declares only
  broker/canonical symbol plus its real deltas from the pack — adding a
  new USD-major or JPY-cross pair no longer means copying and hand-editing
  a 65-line block. Purely structural: verified the fully-expanded/merged
  config is byte-identical to the pre-refactor YAML for every instrument.
- Manual /algo execution now runs one dedicated asyncio worker per live symbol
  (intent bridge + event reconcile dispatch into per-symbol queues) so many FX
  pairs stay current without one symbol blocking another.
- FX manual /algo channel cards show **Entry Price** (single entry-at level) instead
  of **Entry Zone** — FX uses entry-at, not XAU-style zones.
- XAU manual /algo ladders book the group TP ladder preferring **shallow**
  volume first (most likely to fill, largest leg), then mid, then deep —
  deep only contributes once shallow/mid capacity is exhausted for a
  slice. Reversed from an earlier deep-first design: deep-first assigned
  the group's closest ordinals (TP1/TP2) to the smallest, least-likely-
  to-fill leg, so if deep (and often mid) never filled at all, no order
  ever existed to hit TP1/TP2 — they silently never appeared on the
  channel even after shallow itself had already booked real profit under
  a later ordinal's label. Shallow now owns the close targets it can
  reliably reach; deep rides as the runner toward the final target.

### Fixed
- Owner Market Map digest no longer deletes and resends an outwardly
  identical card every scan tick. ``map_materially_changed`` grouped
  entries/rails by their **full** internal tag list, but the rendered card
  only ever shows the top few tags by priority (``_compact_tags``/
  ``_compact_rail_tags``) — a low-priority tag like "price inside" (lowest
  ``_tag_priority``) flips on/off as live price crosses a zone edge without
  ever reaching the visible card, so the scan loop treated that invisible
  flip as a material change and spammed the owner DM with a "new" message
  that read the same as the last one. Change detection now compares the
  same tag selection that actually gets rendered.
- Manual /algo **close** channel cards no longer report a lower pip count
  than the highest TP already booked (e.g. TP4 +160 then closed +130) —
  ``finalize_manual_group`` and ``group_result`` handling keep the peak
  reached across booked legs / runner telemetry, not the last leg's blend.
- Manual /algo TP channel posts no longer crash with ``NameError: _win_wings``
  after #371 — restore the helper accidentally dropped from ``trade_ops.py``.
- Manual /algo TP book pip math now uses the **booking leg's own** actual
  entry-to-exit distance (``leg_realized_pips``, already computed correctly
  per leg by AutoTradeEngine.cs), not a shared "deepest filled" reference
  blended across the whole group — a leg's own TP hit now reports that
  leg's own real pips, not another leg's.
- After TP1, remaining XAU ladder legs still publish ``stop_moved`` even when
  shallow-first volume fully closes the shallow clip. The current policy now
  uses the group-economic protected stop documented above rather than a
  separate fill-level BE for each leg.
- Manual /algo BE/TP channel updates still acquire when a lifecycle event
  omits ``symbol`` or ``position_id`` — route by ``candidate_id`` / intent.
- Manual-algo / FX CI tests no longer assume a single limit order or brittle
  TP-slice comment strings after the XAU ladder redesign — smoke checks verify
  placement; multi-leg cases opt in with ``manualSingleEntry: false``.
- XAU manual /algo ladder fills no longer spam the channel with one TP/SL
  update per entry leg — progress is booked and posted from the furthest
  signal-level TP/SL only (trailing legs at the same level are ignored).
- Manual /algo ``manual_limit_placed`` no longer posts a
  "⏳ limit placed — waiting for fill" channel card. A multi-leg entry
  (shallow/mid/deep) publishes one of these events per leg with no dedup,
  so the channel got the identical card 2-3x per signal. The owner-only DM
  (off by default) still records it; the real "🟢 active" card on fill
  already tells the channel the position is live.
- Telegram ``CHANNELS`` / ``SYMBOLS`` routing rebuilds from
  ``live_instruments()`` on each access instead of freezing at process import,
  so a newly live pair routes channel fan-out after config reload/restart without
  a stale map missing the symbol.
- XAU manual /algo now cancels unfilled shallow/mid/deep entry clips as soon
  as any TP books (``unfilled_leg_after_tp_policy=cancel``). Hitting TP1 no
  longer leaves the rest of the entry ladder working on the broker.
- FX owner manual ``/algo`` uses a single entry-at price (no entry zone) and
  defaults the setup tag to ``key-level`` the same way XAU short-form DMs do.
- FX owner manual ``/algo`` parsing no longer crashes on
  ``EffectiveInstrumentConfig.stop_envelope``; default protective stops now
  read ``execution.reaction.stop_min_pips`` / ``stop_max_pips`` like the rest
  of the FX execution stack.
- XAU owner manual DMs accept a single price (``xau buy 4078 / algo``) as
  well as the existing entry-zone shorthand (``4078-75``).

### Added
- Owner `/trade [SYMBOL] BUY|SELL …` command: lists configured live manual
  books when called without a signal, resolves configured broker aliases, and
  submits through the same parse/news-guard/store/broadcast/algo path as the
  legacy free-text DM.
- Safe symbol-onboarding contract: reusable instrument packs reject identity
  and rollout fields, every packed instrument must declare rollout explicitly,
  and the resolved manifest carries each instrument's manual execution profile.
- ``instrument_packs`` top-level CONFIG_FILE section: declare reusable FX packs
  (e.g. ``fx_usd_major_v1``) and go live a pair with ``pack: …`` plus
  ``broker_symbol`` / ``contract`` / ``analysis.zones`` overrides only.
- ``manual_algo.sizing.fx_volume_multiplier`` (default ``1.5``): manual /algo FX
  candidates stamp ``risk_multiplier`` and ctrader-engine scales equity-table
  lots before placing the limit order.
- Owner FX manual /algo DMs: ``eurusd buy 1.15007 / algo`` (and GBPJPY,
  USDJPY) auto-fill a 1:2 protective stop from each pair's stop envelope,
  a 1R/1.5R/2R partial-exit ladder with policy close ratios, and a single
  resting entry — BE at 1R and trail to 1R after 1.5R match autonomous
  ``fx_fixed_2r_v1`` management on the V6 manual-algo executor.
- ``/trade_stats`` without a ``SYMBOL`` argument now shows a per-symbol
  net/win-rate overview (XAU, EURUSD, GBPJPY, …) above the combined books.

- USDJPY joins EURUSD and GBPJPY as demo-live: `fx_fixed_2r_v1` policy, own
  pip/lot/zone geometry (pip 0.01, pip value ~6.27/lot at current spot), and
  a Tokyo+London+NY reaction-publish window (`0-3,7-11,13-16` UTC) reflecting
  its liquidity across all three sessions as a USD/JPY major.
- GBPUSD joins EURUSD and GBPJPY as demo-live: `fx_fixed_2r_v1` policy, a
  London+NY reaction window (`london_ny`), and EURUSD stop-envelope geometry
  (10–18 pip protective stop) with matching FX price-unit geometry.
- Per-symbol position-management mechanisms, grounded in each pair's real
  2026 behavior:
  - USDJPY: a defended-level guard hard-blocks new entries within a
    configurable price buffer of a macro-significant level. Japan/the US
    ran a record ~¥11.73T joint intervention specifically when USDJPY
    breached 160 (dollar snapped 163→~156-157, a 600+ pip reversal); with
    spot sitting at ~159.47 when this shipped, USDJPY is configured with
    `defended_levels: '160'` and a 100-pip buffer.
  - GBPJPY: a new `fx_fixed_2r_frontload_v1` policy front-loads partial
    exits (40%/25%/35% vs the standard 25%/25%/50%) — same 1R/1.5R/2R
    ladder, more of the win locked in at 1R before a violent snap-back can
    give it back (ATR(14) ~180 pips/day vs EURUSD's ~70). Also gains an
    event-cluster news guard: when both GBP and JPY have a high-impact
    calendar event within 48h ("volatility clusters" — a BoE print and a
    BoJ statement compound rather than add), the news guard widens from
    the normal 30-minute single-event window to 3 hours around whichever
    event is nearer. Off by default (`event_cluster_guard_enabled`);
    currently only turned on for GBPJPY.

### Fixed
- V8 trade plans no longer enter `recovery_required` when every leg vanishes
  from the broker with an `Unknown` close reason and no deal fill price — the
  common pattern after an owner manual close on cTrader when the short deal
  window misses the exit. The runtime now finalizes with the live executable
  quote (bid for longs, ask for shorts), matching V6 manual-close handling.
  Live-quote selection compares `plan.Analysis.Direction` as `"BUY"`/`"SELL"`
  (the V8 contract string), not the `TradeDirection` enum — that type mismatch
  is what blocked PR #359's ctrader-engine image from compiling.
- Fix ``IndentationError`` in ``format_stats`` (PR #360) that crash-looped the
  trading bot on startup, taking down owner DMs, manual ``/algo`` arming, and
  all Telegram command handlers.

### Changed
- Price-action, Market Map, mapped-zone, range/trend, and HFS paths now consume
  one effective instrument runtime view. Pip floors, price identities,
  liquidity tolerances, trigger buffers, and M1 precision are derived from the
  active symbol instead of inheriting XAU's `0.1` pip and two-decimal geometry.
- EURUSD and GBPJPY now use the explicit ``fx_fixed_2r_v1`` execution policy:
  partial exits of 25% at 1R and 25% at 1.5R, then the remaining 50% at 2R,
  calculated from the final planned entry and protective stop. TP1 enables
  protected break-even; booking 1.5R trails the runner to 1R. FX no longer
  inherits XAU's absolute pip ladder; XAU and equity-table sizing are unchanged.
- FX technique and scalp entries use a two-clip micro-grid (market + one deeper
  limit) instead of XAU's five equal legs, configured via ``targeting.entry_clips``.
- V8 trade plans now finalize and report win/loss when the owner closes a
  position directly on the broker. Manual/external closes publish
  ``position_closed`` with the broker execution price and signed pips instead
  of stalling in ``recovery_required`` or misclassifying near-stop exits as SL.
- Algo-auto (V6) tracked positions do the same: a broker-side close reports
  signed pips from the recovered deal fill or live quote, not from the
  protective stop, and Telegram no longer invents an SL loss from ``stop_pips``.

### Fixed
- After TP1 moves the stop to break-even, a broker BE fill that cTrader
  omits from the short deal/order window now closes the plan as
  ``position_closed`` (highest TP archived) instead of
  ``GROUP RECOVERY REQUIRED unknown close``.
- EURUSD Market Map no longer rounds prices such as `1.08543` to whole numbers
  or applies XAU's map radii/change threshold. FX map bands, fallback levels,
  scalp rails, mapped-zone minimum widths, and material-change detection now
  use per-instrument price units; GBPJPY receives the same three-digit-safe path.
- FX fill, route, TP, close, and trailing-stop cards now retain the instrument's
  configured price digits. Full-TP prices use the event symbol's pip size rather
  than adding XAU's `0.1` pip to EURUSD or GBPJPY entries.
- FX PA no longer creates false confluence from absolute `0.1` liquidity and
  retest tolerances, collapses distinct zones/context IDs at two decimals, or
  evaluates HFS with the global XAU runtime policy.
- The same-wall overlap exemption is now limited to technique/confluence
  setups. Key-level and unfitted range entries contained in opposing structure
  are hard-blocked again instead of slipping through the final V8 gate.
- Legacy XAU policy evaluation no longer crashes while reading instrument-only
  `targeting.entry_clips`; it retains the five-clip default, while FX resolves
  its configured two-clip route at the instrument's own price precision.
- V8 close-reason classification no longer promotes an ambiguous vanish to
  stop-loss by comparing the exit to ``CurrentStop`` when no deal execution
  price was recovered (the same tautology V6 already fixed).
- Algo-auto missing-position P&L no longer falls back to ``CurrentStopLoss``
  for manual or unconfirmed closes, which made winning platform closes look
  like stop-outs.

- Private FX scalp/trend candidates now carry their canonical symbol through
  policy evaluation, preventing silent fallback to XAU stop and target
  geometry.
- V8 plans stamp ``risk.max_volume`` from each instrument's ``max_lots ×
  volume_units_per_lot`` (XAU 100_000, EURUSD/GBPJPY 100_000_000). The
  gold 100_000 cap on GBPJPY was 0.01 lots and rejected the 17 Aug HFS
  Range Sweep before submit (``equity_table_above_broker_maximum``).
- Mapped thesis rearm no longer crashes every M1 tick: picking the OHLC
  frame no longer bool-coerces a pandas DataFrame (``frames.get("M1") or …``).
- Close / reject / expire leave the autotrade root card intact (no
  ``TERMINAL`` rewrite) and drop it from the live Price-now index so a
  still-WAITING-FILL body cannot keep editing after the trade is dead.
- Setup-card publish test expects status-only edits when direction/strategy
  already match; wrong-direction forming bodies still get a full rewrite
  (regression coverage for the #333 terminal/card refresh path).
- ``/trade_delete`` on a still-pending algo-manual limit cancels the broker
  order first, then hard-deletes the row/posts on confirm (``🗑 deleted``).
  That is not ``/trade_cancel`` — cancel leaves a cancelled lifecycle card.
  Hard-delete also clears ``manual_algo_charts`` so FK rows cannot block it.

### Added
- EURUSD and GBPJPY go **live on the demo account** (same VIP/public Telegram
  channels as XAU). Pip/lot geometry is per instrument: EURUSD pip 0.0001 /
  100k / pip-value 10; GBPJPY pip 0.01 / 100k / pip-value **7** (JPY quote).
  Equity-table lots still apply; broker volume uses each symbol's `LotSize`.
  Zone merge/round/FVG widths are FX price units, not XAU dollars. Live
  resolve failures still fail closed (whole feed). Confirm broker symbol
  names (`EURUSD` / `GBPJPY`) on first deploy.
- Autotrade Fibonacci + ATR-normalized velocity/acceleration math: swing Fib
  ladders soft-boost confluence (`fib_touch`), dealing-range
  deep_discount/deep_premium at 0.382/0.618, HFS impulse preferred band
  0.382–0.618, and a Telegram **Math** line (`fib` / `v` / `a` / `PD`) on
  forming cards. Momentum Ride hard VA gate stays off unless
  ``MOMENTUM_VA_GATE_ENABLED=true``.
- Owner ``/trade_modify [SYMBOL] #N entry lo-hi sl X tp a/b/c`` (VIP
  ``modify #N …``) rewrites levels on an **unfilled** signal, deletes the
  old VIP/public cards, and posts a fresh entry message with the same
  ``#N``. Resting algo limits cancel first, then re-arm with a bumped
  intent revision on broker confirm.

### Changed
- ``/trade_stats`` (and the weekly recap) show AUTO TRADE and ALGO MANUAL
  as separate books with their own net, winrate, and setup lines. Combined
  unique is a footer only when both books have trades.

### Fixed
- HFS concurrent risk no longer sticks after multi-clip fills. Clip
  ``order_filled`` events count once per group, and each M1 cycle drops
  ghost ``open_positions`` when the broker/plan book is empty.

### Fixed
- Autotrade Integrity stays aligned with live close-card edits and
  broker-recovery metric snapshots. Leftover Range Edge opposing-containment
  pytest is deselected with the other retired V7 opposing fixtures.

### Changed
- Technique and Confluence Zone orders use the same five-clip scalp
  micro-grid as HFS (equal clips into the structural zone). Key Level
  reaction stays single-market. Momentum-chase HFS stays off unless
  `HFS_MOMENTUM_CHASE_ENABLED` is set. Dead private-trend worker intents
  are no longer built.

### Changed
- Spot-loop ZoneWatch reuses one OHLC window cache per eval so several
  active zones do not each ZRANGE M1/M5.

### Changed
- Closed-bar dispatcher no longer prefetches H1/M15/M5 on every M1. ZoneWatch
  and HFS fill the shared cache on demand. M5 still prefetches M1/M5/M15/H1
  for scanner.

### Changed
- Idle M1 worker ticks load leftover StrategyMatch first. With none, they
  rearm on M1 only and write a thin `last_gate` (`idle_no_match`) without
  private-gate, market-map, regime, or trend pandas. Scanner/ZoneWatch
  technique analysis is unchanged. A leftover match still runs the full
  worker publish path.

### Changed
- Idle M1 worker ticks skip leftover StrategyMatch routing and TradePlan V8
  publish when Redis has no match. Rearm, private-gate telemetry, and
  last_gate snapshots still run. Scanner-routed matches still publish.

### Changed
- Closed-bar dispatcher prefetches M1/M5/M15/H1 once and reuses those Redis
  windows for ZoneWatch, HFS, scanner, and worker. ZoneWatch still runs
  first so full HTF prefetch cannot delay activation; M1/M5 loads during
  activation populate the same cache.

### Changed
- Closed-bar dispatcher runs ZoneWatch M1 and HFS before scanner/worker so
  activation is not blocked behind detector analysis.

### Changed
- Closed-bar handling uses one `bars:new` dispatcher (scanner, worker,
  ZoneWatch M1, HFS) instead of four Redis subscriptions. ZoneWatch still
  listens to `spots:new` for in-zone activation.

### Changed
- Owner Telegram I/O runs through one priority actor (fill/root before
  Price-now). Forming-card live price updates every 5s (0.5 min move) and is
  dropped while flood-paused. ZoneWatch still throttles spots to 3s except the
  first tick inside a cached zone. Close-reason DealList lookup is 2s and does
  not retry unbounded on timeout. A flood-limited event retries once (5s) then
  the stream cursor advances instead of stalling 60s.

### Changed
- Docs refreshed to the current multi-service stack: README and
  `docs/architecture.md` describe algo-bot + ctrader-engine + Postgres +
  Redis + ZoneWatch → TradePlan V8; operations/deployment/bot-commands no
  longer document SQLite as the store. Added
  `docs/technique-zonewatch-publish.md` for technique/Confluence activation
  (chase, closed-bar invalidate, opposing overlap, location extremes).
- Scalp equity-table sizing: when account equity is below `$2,000`, a stamped
  scalp `risk_multiplier` above `1` now books **1.5×** table lots (e.g. `0.10`
  → `0.15`) instead of doubling. Reaction (`1.0`) sizing is unchanged; equity
  at/above `$2,000` still applies the stamped scalp boost.

### Fixed
- Root Telegram card stays in sync with the live order: fill rewrites
  `IN ZONE · WAITING FILL` before the manage reply; expire/reject/cancel and
  close change the head to TERMINAL and drop Price-now tracking. If publish
  never posted a root, fill/close recover one from the TradePlan match or
  from the lifecycle event itself (no 2s standalone gap).

### Fixed
- Technique / Confluence ZoneWatches can activate and publish: non-zero chase
  budget, closed-bar-only decisive break, activate remain/reject logs,
  `STRUCTURAL_SETUPS` membership, overlapping map opposing filter, and
  extreme location allowance for techniques (merged via #303).

### Fixed
- Reaction publish no longer treats a Market Map band glued to the live/
  planned price as opposing structure ahead (`raw_room≈0` /
  `opposing_barrier_room_below_cost`). Shared-boundary filter now also
  matches the planned entry; true interior barriers (fe023) still hard-block.
- Cut Redis SCAN thrash that was saturating the bot event loop: zone watches
  list via a membership index (`SMEMBERS`) instead of keyspace SCAN, regime
  alert delivery probes configured symbols with a 30s throttle, and spot-driven
  zone re-eval is capped at 2s.
- Forming-card create no longer indexes `message_id=0` placeholders into the
  live price-track set, so Telegram is never asked to edit a reserved id during
  the send round-trip.
- Scanner observations without a canonical executable match no longer reserve
  the four-hour Telegram band dedup and suppress the forming card when that
  same structure later becomes executable.
- `/trade_stats` now ingests autonomous and manual Algo results through an
  independent durable cursor and backfills retained executor events at
  startup, instead of depending on the owner Telegram delivery cursor.
- Broker-confirmed `/trade_cancel` results now reply to every persisted VIP
  and public signal post; manual Algo request/override acknowledgements no
  longer show redundant waiting/awaiting text.
- TradePlan V7 TP and close events now carry and display the achieved pip count,
  and stats preserve the highest archived TP rather than understating a trade
  after its residual exits at BE or SL.
- Serialized cTrader access-token reads with account-list/account-auth requests,
  preventing startup health checks from queuing a stale token while proactive
  refresh rotates it and then failing auto-trade with
  `CH_ACCESS_TOKEN_INVALID`; transient auto-trade session faults now retry
  inside the still-healthy feed session instead of leaving execution stopped.

### Added
- Authority-neutral grouped `runtime_config` reads for all 140 eligible
  analysis, strategy, actionability, and lifecycle production call-sites.
  Generated Phase 2F inventory and AST guards enforce zero remaining or
  dynamic legacy reads, while process-isolated parity covers exact values,
  types, truthiness, and representative decision snapshots under both legacy
  and canonical authority. Trading behavior, ENV/Compose, execution, risk,
  contract, C#, and the default `legacy` authority remain unchanged.
- Authority-neutral grouped `runtime_config` reads for bootstrap, logging,
  Telegram/delivery, calendar, weekly reports, watcher, and OHLC consumers.
  Legacy authority now exposes an immutable legacy-backed canonical view while
  canonical authority exposes the validated Python model; generated AST and
  reverse-map guards prove all 127 eligible reads migrated with value/type
  parity, while the default remains `legacy` and rollback remains independent
  of canonical loading.
- Selectable canonical Python configuration authority behind the restart-only
  `APEXVOID_CONFIG_AUTHORITY` loader control. The default remains `legacy`;
  explicit `canonical` validates a frozen 387-leaf Python/shared projection,
  exposes the existing 316-field/four-property facade, excludes 50
  cTrader-only fields, fails closed, emits secret-safe startup diagnostics,
  and supports deterministic restart rollback.
- Non-authoritative Phase 2D1 configuration activation rehearsal: an
  AST-backed legacy `Settings` usage inventory, generated immutable Python
  access map, read-only 316-field/four-property canonical facade, local-only
  authority and rollback models, explicit readiness blockers, secret-safe
  diagnostics, and reproducible Python/.NET verification commands. Legacy
  `Settings` remains authoritative and no production consumer is migrated.
- Non-authoritative Phase 2C configuration shadow loading: immutable
  `conservative`/`demo` profiles, deterministic source precedence,
  per-layer alias conflict detection, field provenance, legacy compatibility
  rules, four-fixture 316/316 parity checks, redacted diagnostics, and an
  offline shadow CLI. Legacy `Settings` remains the only active runtime loader.
- Source-generated System.Text.Json metadata and a production-path startup
  contract self-test for TradePlan V7, plus durable C# executor
  acknowledgements and per-stream rejection records.
- Durable Scanner -> Worker handoff on Redis Stream
  `auto_trade:strategy_match_ready` (schema v1, `algo-worker` consumer group)
  with duplicate suppression, pending-entry recovery, canonical
  `StrategyMatch` reload, startup reconciliation, and no-op acknowledgement
  for terminal or already-published setups.
- Typed scanner `ExecutionEligibility` contract. Invalid geometry, opposing
  target room, ambiguous cross-side structure, key-role mismatch, broken
  support/resistance routing, disabled counter-bias, tier C, and provisional
  R/R failures remain auditable analysis-only observations but cannot create
  an executable match, setup lifecycle, or queued card.
- Truthful one-card lifecycle snapshots: `QUEUED`, `PREFLIGHT`,
  `WAITING RETEST`, and `PLAN PUBLISHED`, including ready-event, scanner, and
  worker timestamps plus quote/zone evidence in route telemetry.
- Restart-safe reaction execution state at
  `auto_trade:execution_confirmation:{setup_id}`, including deterministic
  retest episode ids, side-aware zone evidence, consumed M1 timestamps and a
  bounded two-bar retest-trigger validity window.
- TradePlan V7 contract (`contracts/autotrade/trade-plan-v7.json`, Python
  `app/autotrade/trade_plan.py`, C# `TradePlanV7.cs`): a single absolute stop
  and a concrete entry instruction (market_watch/single_limit/limit_ladder)
  declared entirely by Python, replacing the V6 `Planned*`/`stop_adjustment*`
  field family that let both services compute a stop and compare. See
  `docs/adr-trade-plan-v7-boundary.md`.
- `AUTO_TRADE_CONTRACT_MODE` (`legacy_v6` default / `shadow_v7` /
  `v7_primary` / `v7_only`) as a new fatal field in the existing Python<->C#
  config-health handshake, alongside `trade_plan_version` and
  `trade_plan_stream`.
- `execution:trade_plans` Redis stream and `execution:plan:{plan_id}` /
  `execution:plan_state:{plan_id}` keys, isolated from `auto_trade:*`.
- Python setup lifecycle state machine (`app/autotrade/setup_lifecycle.py`,
  `analysis:setup:{setup_id}`) and a `TradePlan` builder from an
  already-confirmed `StrategyMatch` (`app/autotrade/trade_plan_builder.py`).
- C# `TradePlanExecutionEngine` (mechanical entry/volume/target/break-even
  decision logic only, not yet wired to broker order submission) plus a
  dependency-boundary test suite proving it never references
  `StructureStopPlanner`, `ResolveExecutionRoute`, or the other legacy
  dual-planning symbols.
- No behavior change from any of the above by default (`AUTO_TRADE_CONTRACT_MODE`
  defaults to `legacy_v6` everywhere); V7 is not yet published, consumed, or
  used to place any order.
- `AUTO_TRADE_POSITION_MISSING_CONFIRMATIONS` (default `2`) and
  `AUTO_TRADE_POSITION_MISSING_RECHECK_SECONDS` (default `3`): a tracked
  position missing from one broker reconcile snapshot is only "suspected"
  missing and stays fully tracked until independently confirmed absent
  across this many time-separated snapshots.
- Confluence-merge zone (`app/analysis/confluence_zone.py`): co-located/
  nearby key level, demand/supply, order block, FVG and breaker structures
  (overlapping, or gap `<= zone_merge_gap`, default `1.0`) collapse into one
  `ConfluenceZone` capped at `zone_merge_max_width` (default `6.0` price
  units) carrying the union of their tags and a stable id (bucketed
  mid/width + sorted tags, mirroring `structural_zone_id`'s scheme). Same
  directional role only - a demand and a supply at the same price never
  merge. `resolve_confluence_zone_id`/`claim_confluence_zone` key a new,
  independent SETNX claim on the merged zone + direction so a second
  strategy resolving onto an already-claimed zone is rejected
  (`zone_already_claimed`) rather than producing a second plan; wired into
  `worker.py::_publish_trade_plan_v7` alongside the existing thesis claim.
- `m1_trigger` (`app/analysis/m1_trigger.py`) supplies optional timing evidence
  for a setup already confirmed on M5: wick rejection, body close, strong
  close, pin bar, engulfing, or hammer/shooting star can re-anchor the stop to
  the trigger wick. Scanner-confirmed reactions do not require a qualifying
  M1 candle while their executable quote is inside the confirmed zone;
  non-reaction families retain their M1 timing policy. No candlestick logic
  crosses into `ctrader-engine`.

### Changed
- `/algo_status` adds compact profile, open group count, observed regime, and
  last route (strategy · status · reason) while staying well under Telegram's
  text limit (soft budget ~1200 chars; handler still hard-clips at 4000).
- V7 publication now retains a seven-day TTL-bound dedup tombstone and a full
  symbol/cycle owner record. The C# executor keeps its restart payload under a
  separate recovery key, preserving the Python plan payload's short TTL.
- Setup-card status is now a typed, atomic, monotonic Redis state. Delayed
  scanner/worker events cannot regress `PLAN PUBLISHED` to queued, preflight,
  or waiting-retest.
- Scanner-confirmed reactions publish in the durable worker attempt only when
  BUY ask or SELL bid is inside the raw entry zone plus contract tolerance.
  Nearby price outside the zone remains `WAITING_RETEST`; same-cycle zone
  re-entry does not require M1, while non-reaction strategies keep their
  family-specific M1 requirement. `AUTO_TRADE_MAX_ENTRY_DISTANCE_PIPS`
  remains only a mechanical executor anti-chase ceiling.
- TradePlan V7 persistence is atomic: deterministic plan key, published state,
  and stream event are committed by one Redis Lua operation, so concurrent
  M1/ready events and crash retries cannot publish two initial plans.
- Confluence merge width is now `6` price units. The #140 actionability,
  key-level ambiguity, and range-context disagreement policies observe by
  default behind explicit flags, so same-side merged structures continue to
  setup confirmation; genuinely overlapping BUY/SELL structures still gate.
- `map_strategy.py` selects mapped zones from `market_map.actionable_entries`
  (the uncapped structural pool) instead of `market_map.entries` (the
  Telegram-display-capped list), so the per-side display cap can no longer
  silently determine which structural zone is reachable for execution.
- Auto-trade Telegram cards no longer say "Algo bot READY" when Python
  merely publishes a V6 candidate; that headline is now "Algo bot PLAN
  PUBLISHED" - READY is reserved for the executor actually arming a plan.
- Scale-in adds (momentum and pullback) share the same volume-split cap:
  each tranche is limited to `AUTO_TRADE_ADD_SIZE_RATIO` (default `0.5`) of the
  initial tranche size, in addition to exposure/risk/add-cap ceilings. Python
  mirror: `app.autotrade.scale_in_sizing`.
- HTF analysis context moved from M30 to H1: the stack is now a single
  H1->M15->M5 source. `CTRADER_TIMEFRAMES` default is `M1,M5,M15,H1`
  (`ctrader-engine` subscribes and backfills H1 directly from cTrader,
  `TimeframeCodec` gained an `H1` mapping); `scanner_htf` default is
  `H1,M15`. M5 remains the setup formation/confirmation timeframe,
  unchanged. `detectors.build_context` now fails HTF bias closed to
  `"unknown"` (not `"up"`/`"down"`, and distinct from the legitimate
  `"range"` state) until H1 has at least 50 closed bars, instead of
  silently falling back to M15/M5-only bias while H1 warms up after a
  fresh subscribe or a redeploy gap.
- Setup delivery is now one forming card per setup (anchored to
  `setup_lifecycle.py`'s `setup_id`, stored at `auto_trade:forming_message:
  {setup_id}` alongside its chat id) with a reply-threaded lifecycle:
  `plan_armed`/`order_filled`/`take_profit`/`stop_moved`/`position_closed`
  reply directly to the card instead of scattering standalone messages
  (`delivery_thread_lifecycle`, default on). Re-detection of the same setup
  edits the existing card (`app/autotrade/setup_card.py`) rather than
  posting a new one. Rejected, invalidated and expired setups have their
  card deleted and produce no message at all - no more "EXECUTOR REJECTED"/
  "SETUP INVALIDATED" spam - and are never re-carded afterwards
  (`delivery_delete_on_terminal`, default on; falls back to editing the card
  to a neutral terminal state if Telegram's deletion window has passed).
  New `ARMED_WAITING_TRIGGER` setups expire via their own `expires_at` if
  price never enters the executable entry zone; a build rejection after
  zone/M1 confirmation and a scanner-detected invalidation for a
  still-waiting setup both route through the same delete-the-card path
  instead of a "rejected" card. A position with no `setup_lifecycle` record
  (eg. an older V6 position) is unaffected - lifecycle replies fall back to
  the pre-P4 position-id reply chain exactly as before.

### Removed
- Remove `AUTO_TRADE_EXECUTE_MAX_DISTANCE_PIPS` and `distance_proximity` as
  positive execution authorization. Distance remains telemetry/ranking only
  and cannot publish outside a strategy entry zone.
- The private M1 range gate (`app/autotrade/gate.py`) and the M1
  mapped-zone reaction (`map_strategy.py::_select_reaction_detailed`'s M1
  touch/rejection detector) no longer originate trade candidates - M1 is
  retained only as input for a future entry trigger, not as an autonomous
  setup source. The M1-reaction path's live-quote zone-widening
  (`entry_low = min(entry.lo - tolerance, price)`) is removed with it.
  Market Map's structural pool (`actionable_entries`) is unchanged and
  still reachable via `_select_reaction_detailed`, which now only ever
  reports the nearest tracked/executable zone (`waiting_for_touch`) rather
  than promoting one to a `StrategyMatch`. `evaluate_auto_scalp_gate` and
  `evaluate_range_box_eligibility` are still called for regime
  classification and status telemetry respectively, but their output can no
  longer construct an `ExecutionIntent`.

### Fixed
- cTrader now verifies the configured market-data account broker before
  symbol resolution, historical backfill or live subscription. A token that
  also grants an IC Markets account can no longer silently feed IC bars while
  the executor is configured for FP Markets; feed and execution both use the
  configured FP Markets account.
- Restore end-to-end V7 runtime consistency: Python no longer discards a
  successful `_publish_trade_plan_v7` result, published setups reconcile
  instead of re-entering preflight/invalidation, and terminal lifecycle
  failures map explicitly without permitting `PLAN_PUBLISHED -> INVALIDATED`.
- Scanner execution eligibility now honors the complete policy result,
  including `allowed`, exact reason, hard-block status, and measured evidence;
  denied setups remain analysis-only even when their provisional R/R passes.
- C# TradePlan consumption no longer depends on reflection-disabled JSON
  overloads. Malformed plans are durably rejected per message, transient
  failures retain the stream cursor for retry, and later valid plans continue
  through the same consumer session.
- Identical Telegram setup-card edits are local no-ops, and Telegram's
  `message is not modified` response is treated as success without traceback,
  fallback card creation, or retry storms.
- Manual `/algo` envelopes now carry an explicit
  `bypass_analysis_gates=true` contract and bypass scanner arbitration,
  confirmation, R/R, barrier, cooldown, and overlap analysis while retaining
  executor broker-mechanical safety.
- Scanner-confirmed structural reactions no longer lose valid entries to a
  forced arm-only worker cycle. In-zone M5 confirmations now run final V7
  preflight and publication in the same call; reactions outside the execution
  zone wait for a side-aware quote retest. Optional M1 evaluation scans every
  eligible unprocessed bar and applies one common zone-intersection gate to all
  six candle patterns, preventing stale triggers from anchoring a later entry.
- Separate scanner observations from actionable setups before lifecycle
  creation. Opposing cross-side reactions now resolve deterministically,
  ambiguous generic key levels remain analysis-only, and the nearest
  opposing `MarketMap.actionable_entries` barrier caps target room before
  reward/risk evaluation. Invalid or zero-room geometry blocks in observe,
  balanced, strict, conservative and demo-eval modes; the worker repeats the
  same pure geometry check before final TradePlan V7 publication. Raw
  observations and measured rejection reasons remain available in scanner
  status, detect logs and metrics without creating a forming card.
- Preserve detector quality when same-side structural detections merge:
  merged quality is now the strongest member's `confluence`, while
  `confluence_tags` remains the separate structural-diversity dimension.
- Keep preflight strategy-route diagnostics (`waiting`, `blocked`, and
  `executor_rejected`) in Redis/history/metrics but make them Telegram-silent,
  removing standalone `Algo bot BLOCKED` cards for invalid stop geometry,
  regime mismatch, entry drift/hard-cap, and equivalent execution vetoes.
  Analysis cards without an executable match now use a neutral
  `ANALYSIS ONLY` label instead of presenting another blocked alert.
- Suppress the scanner's remaining legacy standalone `SETUP INVALIDATED`
  Telegram fallback. Broken structures now only retire scanner watch state;
  lifecycle-backed setups still transition terminal and have their forming
  card deleted, while detections without a setup record remain log-only.
- Wire `merge_confluence_zones` into scanner detection and forming-card
  identity: co-located same-side key-level / demand / supply / OB / FVG /
  breaker detections now share the merged zone id, union tags, one setup,
  one forming card, and the exact same execution claim instead of producing
  duplicate detector cards before the existing one-order-per-zone guard.
- Move the shared execution-policy reward/risk check into setup eligibility:
  setups below their family's `min_reward_risk` are recorded as
  `rr_pre_gate` but never confirm or form a card. The plan-build R/R check
  remains authoritative after quote-in-zone eligibility and optional M1 timing;
  a late failure expires and silently deletes the forming card instead of
  posting BLOCKED spam.
- Broker SL/TP exits discovered by reconcile without a confirmed OrderType no
  longer show `reason unconfirmed`. Close reason is inferred when the exit
  sits on the protective stop — both a clean full SL before any TP and a BE
  stop-out after booked targets. After booked TPs, Total /
  `group_realized_pips` reports the highest target reached (e.g. TP2 = 60)
  instead of a volume-weighted blend diluted by the BE residual (~22.8).
- Manual / algo / algo_manual journal history and `/trade_stats` now record
  the highest TP/pips hit (`legs_achieved_pips`), not a volume-fraction or
  lot-weighted net that dilutes booked targets with a later BE residual.
- Break-even buffer direction: `StopTrailPlanner.ProtectedBreakevenStop` had
  BUY/SELL swapped (adverse-side cushion instead of profit-side protection),
  moving a SELL entry 4100.74 BE+6 stop to 4100.80 instead of the correct
  4100.68. Corrected to BUY entry+buffer / SELL entry-buffer; never-worsens-
  an-existing-stop behavior unchanged.
- Independent autonomous strategy groups on a non-hedged (netting) broker
  account now fail closed before broker submission
  (`independent_strategy_requires_hedged_account`) instead of silently
  collapsing into the existing net position and blending two strategies'
  SL/TP - previously only opposite-direction groups were rejected, so two
  same-direction independent strategies (the incident: Trendline Reaction
  and Key Level Reaction, both SELL) could both be admitted.
- `ReconcileAsync` no longer deletes a tracked position's state and
  publishes `position_closed` after a single broker snapshot omits it;
  absence must now be independently confirmed across
  `AUTO_TRADE_POSITION_MISSING_CONFIRMATIONS` time-separated snapshots
  first (`position_missing_snapshot_suspected` /
  `_confirmed` / `_recovered`).
- Added a fatal-event guard (`broker_position_identity_group_conflict`) if
  the broker ever returns an already-tracked PositionId for a distinct
  independent group, so the existing group's state cannot be silently
  overwritten and no further autonomous groups are admitted until resolved.
- Block opposite-direction autonomous initial groups before stop/route planning:
  worker preflight rejects with `opposite_initial_group_active` when a tracked
  initial position exists on the other side; the C# executor runs the same guard
  before route resolution so rejections no longer surface as misleading
  `final_protective_stop_contract_mismatch` when e.g. SELL is open and BUY is
  attempted.
- Suppress redundant `SETUP INVALIDATED` owner alerts after autonomous entry:
  only Telegram forming cards are tracked (not every claimed detection),
  overlapping setups share one level-band watch, open same-direction positions
  silence further invalidation pings, and `opened` clears the watch state.
- Decouple `SETUP FORMING` card volume from the execution digest: advisory
  cards are capped by `SCANNER_CARD_TOP_N` (default `2`), always suppress
  overlapping opposing directions, and deduplicate structural reactions by a
  stable level bucket instead of their jittering execution `structural_id`.
  Candidate tracking and publication remain unchanged.
- Align the C# scale-in eligibility gate with the adverse-side
  protected-breakeven stop produced after TP1. Momentum and pullback adds now
  accept the configured BUY `entry - buffer` / SELL `entry + buffer`
  threshold while still rejecting stops even one tick less protected.
- Make protective-stop contracts route-aware: market candidates validate the
  entry-independent raw/base stop, source, adjustment, clamp, and zone identity
  while trading the stop recomputed at the live entry; resting
  `single_limit`/`zone_split` contracts retain strict entry, distance, and pip
  equality. This prevents normal publish-to-fill drift from causing
  `final_protective_stop_contract_mismatch`.
- Make entry contracts route-aware: market candidates observe publish-to-fill
  drift without rejecting it while the existing 10-pip entry-zone cap remains
  the chase guard; resting entries remain strict. Correct the losing-side stop
  metric to `final_stop_not_on_losing_side`.
- Correct ApexVoid Algo break-even protection to **BE+6 broker ticks**
  (`AUTO_TRADE_BE_BUFFER_TICKS=6` × tick `0.01` = **0.06** price), not
  6 trading pips × `pip_size=0.1` (= 0.60). Buffer stays on the adverse side
  of fill: BUY `4087.66` → `4087.60`; SELL `4087.66` → `4087.72`. Config
  health compares `break_even_buffer_ticks` and `symbol_tick_size`; Telegram
  Risk Protected cards report `BE+6 ticks` and `Buffer: 0.06`. Deprecated
  `AUTO_TRADE_BE_BUFFER_PIPS` is read as a tick count only.
- Align autonomous publication with the executor entry-distance hard cap
  (`AUTO_TRADE_MAX_ENTRY_DISTANCE_PIPS`): adaptive strategy drift stays an
  observation tolerance, Algo bot READY / candidate XADD require the executor
  envelope, and outside-cap setups emit Algo bot WAIT while remaining retained.
- Rename Telegram route cards from AUTO READY/WAIT/BLOCKED/CHECKING to
  Algo bot READY/WAIT/BLOCKED/CHECKING.
- Rename owner Telegram menu commands from `/auto_*` to `/algo_*` (legacy
  `/auto_*` aliases remain), and make `/algo_status` report failures instead of
  failing silently when the status card errors or exceeds Telegram's length limit.
- Resolve concrete execution routes (`market` / `single_limit` / `zone_split`)
  before protective-stop planning for Key Level, Trendline, and other
  reaction families so strict stop contracts no longer publish unresolved
  `either` and mismatch at the executor.
- Suppress target evaluation on pre-fill quotes; enrich stop-moved Telegram
  cards with TP trigger context; deliver one canonical terminal Telegram
  result per trade group.
- Add a recovery-only `broker_reconciling` state: recovery claims never write
  normal `processing`, an expired recovery lease stays recovery-required, and
  a crashed recovery worker can never decay into a normal retry that places a
  duplicate order. `broker_outcome_unknown` releases to `retryable_error`
  only from the recovery-active state after the absence quorum.
- Heartbeat the recovery lease across the whole broker reconciliation
  (group-plan load, snapshots, delays, final fenced mutation); on ownership
  loss the stale recovery worker stops without counting confirmations,
  releasing the record or deleting the group plan.
- Persist broker-absence confirmation progress durably in Redis with a
  fenced, Redis-time-separated counter: an immediate process restart cannot
  accelerate the quorum, stale recovery owners cannot increment it, and
  progress survives recovery crashes. Validate quorum timing fatally at
  startup (confirmations ≥ 2, positive recheck interval, timeout covering the
  configured quorum).
- Validate structured candidate execution records identically in Python, C#
  and Redis Lua: explicit supported `version`, explicit known `state`, exact
  identity — no defaults, no fallback to `published`, no legacy downgrade for
  malformed JSON; publication reconciliation refuses restoration over them.
- Persist the actually resolved execution route and the exact submitted
  client order IDs in the group plan before the first broker side effect
  (including `either` routes resolving to market/limit/zone), expose the
  broker-echoed `ClientOrderId` on positions and pending orders, prioritise
  exact client-order identity in recovery matching, treat mismatched exact
  identities as conflicts, and adopt partial zone outcomes instead of
  resubmitting or confirming absence.
- Require consecutive broker absence confirmations (and deterministic client
  order identity) before releasing a recovery-required candidate for retry, so
  delayed broker visibility cannot create a duplicate order; expire
  `broker_submitting` into recovery rather than normal reclaim.
- Fail closed on unknown planned execution routes and incomplete planned entry
  / leg-entry contracts before any broker mutation.
- Require exact `candidate_id` and `stream_event_id` on structured execution
  records in Redis Lua, Python reconciliation, and C# parsers (legacy plain
  markers stay conservatively compatible).
- Cancel lease-ownership tokens before best-effort heartbeat metrics, and
  separate `broker_response_unknown` from `executor_lease_lost_after_broker`.
- Make retryable candidates reclaimable with a typed claim disposition so a
  failed attempt can be retried without advancing the stream cursor, and keep
  `broker_outcome_unknown` out of the normal retry path until deterministic
  broker reconciliation adopts or disproves the order.
- Fence every lease-owned mutation on exact candidate, stream-event and lease
  token identity (a missing token never authorises completion), keep terminal
  records immutable, and heartbeat the lease through long broker calls so a
  successor cannot claim mid-placement.
- Resolve the execution route and planned entry before validating the final
  stop; publish the same planned entry from Python; preserve the approved
  absolute stop after fill slippage; require an exact opposing-zone identity
  for pushed stops; and keep retryable / broker-unknown lifecycle states
  nonterminal so a successful retry is not refused as a backward transition.
- Decode structured candidate records with `cjson` during publication
  reconciliation, recognise every executor state, and refuse unknown legacy
  markers instead of treating them as retryable.
- Enforce a shared final protective-stop contract (`stop_plan_version=2`) so
  Python-approved final stop equals C# validated stop equals broker stop;
  fold opposing-zone push into the planner and reject
  `final_protective_stop_contract_mismatch` before any broker mutation.
- Replace scalar candidate markers with structured execution records and
  two-phase all-or-nothing publication reconciliation that preserves executor
  progress (`processing`/`ordered`/…) without partial ownership restores.
- Fence executor claims with token-owned renewable leases so stale workers
  cannot renew, transition, complete, release, or submit for a successor;
  mark post-broker uncertainty as `broker_outcome_unknown`.
- Separate lifecycle history from lifecycle transitions: telemetry and
  unknown events no longer default to `managing` or write
  `lifecycle_state:service`.
- Preserve ranked-intent priority under concurrent delivery with a token-owned
  cycle arbitration lock, typed publication outcomes, and terminal-only
  fallback; make the Redis stream authoritative and reconcile orphan
  candidate/reaction/thesis/cycle claims without another `XADD`.
- Evaluate Python reward/risk against the same Decimal protective-stop plan as
  the C# executor, carry candidate stop-plan v1 in contract v6, and reject
  cross-service differences beyond one symbol tick.
- Bound Redis group plans with lifecycle TTLs and remove them after rejection,
  dry-run, rollback, cancellation, range flip, full TP, or terminal closure;
  clear stale terminal reasons when a route later recovers.
- Finish the autonomous execution-integrity pipeline: every scanner/private
  intent now passes side-effect-free typed preflight before arbitration, one
  initial owns each closed M1 cycle atomically, exact preflight/arbitration/
  publication evidence is retained, and production Redis scripting fails
  closed without orphan candidate/reaction/thesis claims.
- Carry tier risk into every C# autonomous initial sizing path, separate order
  type from entry distribution, compute fill-relative targets from broker
  fills, enforce absolute/hybrid structural targets, and preserve exact manual
  `/algo` TP prices through reconciliation.
- Stop same-match replay from inflating confluence, make private range IDs
  formation-episode aware, render real range-side ownership state, and
  attribute status to the exact candidate/strategy that published.
- Make the autonomous execution pipeline single-winner and crash-safe: a
  cross-engine arbiter now selects at most one same-direction initial intent
  per M1 cycle, C# rejects opposite or already-active initial groups, candidate
  claim plus stream append is atomic, and the processing lease is 120 seconds.
- Keep Private Range producer-owned by its native M1 auction detector, resolve
  and persist range context only after the final private observation, carry a
  stable formation-episode ID across small rail drift, and prevent rail rearm
  while a candidate, pending order, or position still owns that side.
- Make `observe` overlap outcomes genuinely advisory, classify missing/invalid
  price data as `data_gap`/`warming_up` instead of chop, enforce chop as a hard
  Range Box/Range Edge eligibility contract, and enforce every declared
  strategy execution-policy field before publication.
- Prefer fresh structural matches over stale high-confluence duplicates,
  tighten narrow-zone and cross-source range compatibility, derive risk from
  the final tier, compute drift from remaining target room, and use the shared
  strategy-aware drift contract for mapped entries.
- Persist exact candidate-to-strategy attribution, symbol-specific status,
  unique route-funnel metrics, material-only route history, private
  range/trend route outcomes, and immediate scanner range withdrawal on a
  missing M5 execution frame.
- Require live producer-owned scanner/private range contexts for Range Box and
  Range Edge; withdraw absent sources immediately, stop resolver TTL refresh of
  source keys, and suppress stale scanner/worker status snapshots.
- Make Forming Cards report `AUTO CHECKING`, `AUTO WAIT`, `AUTO BLOCKED`, and
  `AUTO READY` from persisted per-match route outcomes; `AUTO READY` is now
  emitted only after the candidate stream `XADD` succeeds.
- Canonicalize StrategyMatch and Mapped Zone options, fail conflicting legacy
  aliases, route every active multi-match independently, and allow C# to
  atomically transition a publisher's `published` claim to `processing`.
- Exclude oversized context-only supply/demand zones from execution barriers
  while preserving them in the analysis pipeline.

### Added

- Add opt-in `SCANNER_GATE_*` M5/M15 structure filters for round-number-only
  anchors, exhausted levels, and low-confluence counter-bias reactions inside
  ranges. All filters default off; enabled rejects are removed consistently
  from cards and execution and recorded as `structure_gated`.

- Added real-Redis production-Lua concurrency/orphan-recovery tests, shared
  Python/C# stop-plan parity fixtures, and pending-fill restart/terminal-plan
  cleanup regressions.

- Added `AUTO_TRADE_MARKET_MAP_GUARD_ENABLED` so Market Map execution and its
  overlap/barrier guard are independently controlled. If omitted, the guard
  follows `AUTO_TRADE_MAPPED_ZONE_ENABLED`.

- Owner DM `/auto_close_all confirm` flattens all open ApexVoid Algo broker
  positions (and cancels pending labeled limits), pauses new entries, and
  books **Total net** from the real broker close fill (not a stop estimate).

- Range Box Scalp trades with Full TP **> 70** pips now scale out 50% at
  +30 pips from the broker fill, then ride the original Full TP for the
  remainder (`AUTO_TRADE_RANGE_BOX_SCALE_OUT_*`). Break-even stop move after
  scale-out stays off by default.

- Promote Key Level, Demand/Supply Zone, Session Level, and Trendline reactions
  to first-class executable scanner strategies (stable structural IDs, shared
  closed-bar confirmation lookback, bias as context not a hard gate). Generic
  `Zone Reaction` is removed from `DEFAULT_DETECTORS`. Mapped Zone remains
  disabled (`AUTO_TRADE_MAPPED_ZONE_ENABLED=false`).

### Fixed

- Owner `/trade_close` on a tracked algo position now drops Redis/engine
  state immediately after the broker fill so reconcile cannot re-book the
  same exit with a stop-loss estimate (duplicate POSITION CLOSED / wrong
  Total net).

- Algo `POSITION CLOSED` cards now include **Total net pips** (volume-weighted).
  Broker reconciliation closes also book the remaining volume into the weighted
  net and emit `group_result`. Partial TP cards show **Leg** pips plus **Net so
  far**. Manual/algo VIP booking measures signed pips from the real
  `broker_fill_price` when present, not only the advertised zone edge.
- Mapped Zone Reaction now allows at most one active initial group per
  structural thesis. A newer M1 touch/confirmation that produces a different
  `reaction_id` for the same `thesis_id` is suppressed via Redis
  `auto_trade:thesis_claim:{thesis_id}` (SET NX / Lua) before publish, with C#
  `active_thesis_group` defence-in-depth. Rearm requires the prior group to be
  terminal, price to leave the *raw* structural zone by
  `AUTO_TRADE_MAP_REACTION_REARM_ATR`, remain outside for
  `AUTO_TRADE_MAP_REACTION_REARM_BARS` closed M1 bars, then re-enter and form a
  newer confirmation. Keep `AUTO_TRADE_MAPPED_ZONE_ENABLED=false` until the
  thesis-lock images are deployed; `AUTO_TRADE_MAP_THESIS_LOCK_ENABLED=true`.
- Telegram ApexVoid Algo cards now show only the essential trade lifecycle
  (`order_filled` / opened, TP booked, risk protected, closed, group result,
  executor rejects). Pre-fill noise (`candidate_published`, `order_submitted`,
  `order_accepted`, `managing`, config/broker fatals) stays in Redis lifecycle
  streams and metrics but is suppressed at the Telegram render boundary. Partial
  TP cards no longer show remaining lot or volume lines.
- Mapped Zone Reaction now executes each structural reaction sequence at most
  once. Match/group identity derives from a stable `reaction_id` (symbol,
  strategy, direction, structural zone, touch/confirmation bar timestamps,
  reaction type) instead of the worker `event_ts` or spot-expanded entry
  bands. Redis `auto_trade:reaction_claim:{reaction_id}` SET NX claims the
  reaction across restarts; `same_thesis` and group IDs follow the reaction,
  and the C# executor rejects `duplicate_reaction_active` without Telegram
  spam. Zone coordinate jitter such as `4054.26–4062.31` vs `4054.08–4062.16`
  resolves to one `structural_zone_id`. Keep
  `AUTO_TRADE_MAPPED_ZONE_ENABLED=false` until verified on demo.

### Added

- Added typed, source-aware structural guard decisions with
  `observe|balanced|strict` policy modes, per-outcome Redis counters,
  `/auto_status` guard diagnostics, and non-destructive zone-reconciliation
  shadow metrics.
- Added a dedicated owner `/algo` execution path that preserves the supplied
  direction, entry zone, absolute SL, TP prices, setup and candidate/group
  ownership. Manual orders may coexist with autonomous or opposite-direction
  exposure on a broker-confirmed hedged demo account.
- Added executor-truth Telegram states for manual requests (`LIMIT ORDER
  PLACED`, `POSITION OPENED`, `DRY-RUN ONLY`, and machine-readable rejection)
  plus fatal Python/C# config-manifest checks for execution mode and Redis
  stream split-brain.
- Added the explicit `demo` auto-trade profile, independent
  same-direction strategy groups, two-sided range analysis, multi-match
  tracking, unified scanner/private `RangeContext`, complete candidate
  lifecycle history, and Python/C# startup contract health manifests.
- Expanded `/auto_status` and execution Telegram cards with account capability,
  config health, resolved range/barriers, both rail states, active matches,
  strategy groups, counters, and real executor lifecycle badges.

### Changed

- Python and C# now resolve one versioned auto-trade configuration contract
  (manifest v2, candidate v5) from canonical environment names. Target/symbol
  sets are canonical in manifests while range target selection remains
  largest-fitting-first at runtime; execution max age and Redis storage TTL
  are separate settings.
- Executor readiness is published at `auto_trade:executor_readiness`.
  Non-hedged demo capability and storage-TTL drift are warning-only, with an
  explicit `AUTO_TRADE_NON_HEDGED_OPPOSITE_POLICY` for opposite exposure.
- Demo evaluation treats HTF bias as scoring/reporting metadata. Valid local
  BUY and SELL structures, including counter-bias mapped zones and trend
  pullbacks, remain executable and tracked; the cross-engine arbiter chooses
  one direction and at most one initial publication per M1 cycle.
- Initial strategy candidates always own independent groups. Only a trend
  candidate carrying an explicit compatible `parent_group_id` can enter the
  scale-in route.
- Demo evaluation does not require flat bot-owned XAU exposure for a
  same-direction initial group. Opposite autonomous initial exposure is
  rejected before broker submission, while duplicate candidate, reaction,
  thesis, group, and pending-order ownership remain independently enforced.

### Fixed

- Fixed the post-23-Jul demo-evaluation frequency collapse: a strategy's own
  key level/supply/demand source is no longer treated as an opposing barrier;
  ambiguous overlaps and temporary drift retain their exact StrategyMatch;
  counter-bias targets adapt around structure; and only confirmed stop-loss
  closures may enforce a zone cooldown.
- Fixed semantically identical Python/C# target ladders (descending versus
  ascending), numeric JSON forms, symbol ordering, FP Markets aliases, and
  demo account aliases being treated as fatal configuration mismatches that
  disabled all autonomous execution.
- Fixed owner `/algo` orders being filtered by autonomous confluence, regime,
  opposing-zone, exposure and scale-in gates, and fixed premature Telegram
  acknowledgement before the cTrader executor confirmed broker action.
- Fixed raw broker-name matching that rejected `FP Markets` when
  `AUTO_TRADE_EXPECTED_BROKER=fpmarkets`; broker identities now ignore spacing,
  punctuation and case.
- Zone-fill no longer hard-rejects when price is already inside the entry zone
  (production: Breakout Continuation SELL ~4025.59 inside 4024.37–4027.45).
  Geometry-aware routing classifies `price_inside_zone` / `invalid_limit_side`
  and falls back to `ProcessSingleInitialAsync` with reason
  `zone-fill geometry invalid; single-entry fallback` when
  `AUTO_TRADE_ZONE_FILL_FALLBACK_ENABLED=true` (default).
- Support/resistance detection is symmetric with dynamic clustering, controlled
  fallback barriers (`source=fallback_local_extreme`), and explicit range
  states (`no_range` / `provisional_range` / `confirmed_range` /
  `post_impulse_range` / `broken_range`). The previous 2-resistance/0-support
  scanner shape now either produces a confirmed fallback support or a
  machine-readable `missing_side_reason`.
- Market Map execute distance gains a small configurable tolerance
  (`AUTO_TRADE_MAP_EXECUTE_TOLERANCE_PIPS` / `_ATR`) so zones slightly outside
  the raw ATR window still execute after unchanged M1 touch + rejection.
- Entry drift is strategy-aware (range / trend / map ATR multipliers) instead of
  a single universal pip gate.

### Added

- Multi-strategy match storage at `auto_trade:strategy_matches:{symbol}` while
  preserving the legacy primary key `auto_trade:strategy_match:{symbol}`.
  Same-thesis setups merge as confluence; distinct theses stay tracked.
- Execution quality tiers A/B/C with risk multipliers
  (`AUTO_TRADE_TIER_A/B_RISK_MULTIPLIER`, post-impulse and one-sided multipliers).
  Tier B raises trade frequency at reduced risk; Tier C stays analysis-only.
- Adaptive range target ladder default `20,30,40,50,70` with 3-pip buffer and
  optional min RR (`AUTO_TRADE_RANGE_MIN_RR`).

### Fixed

- Regime classification no longer treats every narrow staircase step as chop.
  Height and containment tests stay as the primary chop signals; an additive
  directional override (LH/LL or HH/HL pairs over
  `AUTO_TRADE_REGIME_DIRECTION_LOOKBACK`, default `120`, with net displacement
  ≥ `AUTO_TRADE_REGIME_MIN_DISPLACEMENT_ATR`, default `4.0`) reclassifies as
  trend when both conditions hold, and records the override in the reason
  list. Ships dark behind `AUTO_TRADE_REGIME_DIRECTION_ENABLED=false`. Every
  scan still writes `auto_trade:regime_compare:{symbol}` with
  `{legacy}:{new}` so the counterfactual can be measured for 48h before
  enabling. The same override feeds the private-strategy regime gate when
  the flag is on so Trend becomes eligible on a directed tape.
- Market Map reaction distance no longer discards zones beyond `1.5×ATR`.
  Tracking (`AUTO_TRADE_MAP_TRACK_DISTANCE_ATR`, default `8.0`) and execution
  (`AUTO_TRADE_MAP_EXECUTE_DISTANCE_ATR`, default `1.5`) are separate: distant
  zones report as `waiting_for_touch` with both distances on `/auto_status`,
  while only the execute window may place an immediate market entry after
  unchanged M1 touch + rejection. Zones beyond track distance report
  `no_zone_in_range`.

### Added

- Added a second scale-in trigger, pullback add, alongside the existing
  momentum add — both now share one set of averaging-down/exposure
  invariants (favorable entry, profitable group, initial reached
  breakeven, every stop known, tranche cooldown, `MaxTranches`) but never
  both fire on the same candidate: fresh in-direction displacement is
  always evaluated as momentum regardless of anything else, otherwise a
  counter-direction/stale-displacement candidate is evaluated as pullback
  if `AUTO_TRADE_ADD_PULLBACK_ENABLED=true` (default `false`). Pullback
  requires no counter-direction BOS since the group opened, a retrace
  ratio from the extreme price back toward the initial entry within
  `AUTO_TRADE_ADD_PULLBACK_MIN_RETRACE`/`_MAX_RETRACE` (default
  `0.20`-`0.70`), the add entry inside a mapped zone on the correct side,
  and an M1 rejection candle; its stop sits beyond the retrace extreme
  (never clamped — a stop that would exceed the trend envelope rejects the
  add instead), and a combined-group-worst-case check
  (`AUTO_TRADE_ADD_MAX_GROUP_RISK_PCT`, default `3.0`) is enforced on top
  of the existing budget-based sizing check, since a pullback add's own
  stop isn't guaranteed to sit in profit the way the initial tranche's
  does.   Every scale-in tranche (momentum and pullback) is capped at
  `AUTO_TRADE_ADD_SIZE_RATIO` (default `0.5`) of the initial tranche's own
  size on top of exposure/risk/add-cap ceilings. Every rejection now
  names both the mode evaluated and the specific condition
  (`auto_trade:add_reject:{symbol}:{mode}:{condition}`), and each tranche
  is tagged `add_momentum`/`add_pullback` in its order message and
  persisted setup so the two are measurable separately from each other and
  from initial entries. Along the way, fixed the reason momentum adds have
  never fired in production (`/auto_status` showed `adds 0` regardless of
  regime): the only function that ever publishes a `regime="trend"`
  candidate never attached the displacement/BOS/opposing-level context
  `ScaleInTriggerPlanner` needs to accept a momentum add — box-scalp
  candidates carried it, trend candidates never did. Ships dark: both the
  new pullback flag and its prerequisite trend-candidate wiring land with
  `AUTO_TRADE_ADD_PULLBACK_ENABLED=false`, so momentum add behavior is
  otherwise unaffected until deliberately enabled.
- Added an inspectable Market Map strategy working set with one-hour Redis
  snapshots, `/auto_status` entry/filter/distance telemetry, rendered-map
  divergence warnings, and a default-enabled quality-gated `counter_bias` reaction
  path whose profit ladder is capped at box EQ.
- Added opt-in broker-confirmed range flip execution for defined box scalps,
  with opposing-edge targets, a `flip_pending` claim, timeout alerts, and the
  existing flat-exposure guard preserved. The feature defaults off.
- Added durable `algo_auto` and `algo_manual` execution ledgers plus per-stream
  fill count, win rate, mean R, total pips, and mean stop distance in trade
  stats and weekly reports. `/algo` remains visible in manual stats while
  `all_unique` removes the duplicate from combined figures.

- Added real broker execution for `/ algo` manual signals (PR 3 of 3):
  `ctrader-engine` now consumes `manual_trade:intents` (via a new
  Python-side bridge onto the existing `auto_trade:candidates` pipeline) and
  places a single pending LIMIT order at the owner's exact entry zone,
  absolute stop loss, and take-profit ladder — never a re-derived structure
  stop or fixed pip ladder like the autonomous box-scalp/trend/
  strategy-match engines use for themselves. Owner-override commands
  (`/trade_close`/`/trade_sl`/`/trade_cancel`) now route to the real
  position/pending order once a signal is algo-armed or filled, instead of
  only ever mutating Postgres/Telegram. Broker fill/TP/SL/close events drive
  the same `trade_ops.py → post_result → broadcast.fanout_update` lifecycle
  path a manually-confirmed signal already uses, so VIP/public channel posts
  update exactly like a manual command would. Ships dark:
  `MANUAL_ALGO_ENABLED` stays `false` by default.

- Added manual-signal broker execution infrastructure (PR 2 of 3; no broker
  executes real orders yet — this PR is plumbing only). `manual_signals`
  gained `execution_mode`/`execution_status`/`execution_intent_id`/
  `execution_revision`/`broker_position_id`/`broker_fill_price`/
  `execution_error` columns; a new versioned `ManualTradeIntent` contract
  (`app.signals.manual_intent`) carries the owner's exact entered SL/TP
  (not a re-derived structure stop) and publishes to the new
  `manual_trade:intents` Redis stream; and manual DM signals now accept an
  opt-in `/ algo` suffix (composes with the existing `/ vip` and `/ scalp`
  suffixes) that arms this contract when `MANUAL_ALGO_ENABLED=true`
  (default `false`). Nothing in this codebase consumes
  `manual_trade:intents` yet — a future `ctrader-engine` change is required
  before an `/ algo` signal can actually place a broker order.

- Added typed scanner-to-Algo strategy routing: the strongest completed M5
  detector match is transported with stable identity, expiry, entry/stop/TP
  context, attribution, and `/auto_status` visibility.

- Added per-position Telegram reply threads for ApexVoid Algo trade events,
  including standalone fallback when the original message is unavailable.
- Added proactive cTrader access-token refresh ahead of expiry, defensive
  `expiresIn` unit resolution, a host-mounted file mirror for rotated token
  recovery after Redis-volume loss, and rate-limited Telegram lifecycle alerts.
- Added an independent two-edge range-box scalp contract for ApexVoid Algo:
  BUY lower-edge and SELL upper-edge M1 rejections, full-position +50/+70-pip
  exits, repeated-touch 60-bar auction boxes, midpoint edge re-arming, stable
  box IDs, and confirmed-breakout retirement.
- Added shareable ApexVoid Algo Telegram cards for entries, full take profit,
  stop protection, warnings, and status without the old Auto Trader branding.
- Added momentum scale-in as independent, structure-stopped tranche positions
  under balance-based group loss, exposure, add-risk, and ladder invariants;
  averaging down is explicitly refused by design.
- Added planned two-limit zone fill (disabled by default), tranche/group tags,
  restart-safe multi-position reconciliation, binding-term telemetry,
  with-adds vs no-adds stats, and `AUTO_TRADE_ADD_REQUIRE_RISK_FREE`.
- Added weighted largest-remainder target splitting, broker-valid adaptive
  target plans for `0.02-0.04` lots, persisted TP ordinals, a monotonic stop
  ladder, and explicit target-weight and break-even-buffer controls.
- Added fingerprint-based cTrader refresh-token seeding with automatic cache
  reset, the `--reset-token-cache` operator command, live-account grant
  warnings, actionable account-grant remediation, and the optional
  `AUTO_TRADE_REQUIRE_DEMO_ONLY_TOKEN` hardening switch.
- Added demo-only cTrader market execution for qualified scalp
  candidates, with Fusion/Hedged/Trading-scope hard locks, one-position and
  freshness/spread/news/daily-cap gates, restart reconciliation, and durable
  Redis candidate/event contracts.
- Added operator-defined balance-band volume planning (`0.02-0.30` lots), a
  server-side `$6.5` stop, and broker-valid partial closes at
  `30/60/90/120/200` pips.
- Added owner auto-trade event DMs plus `/auto_status`, `/auto_pause`, and
  `/auto_resume` on both Telegram bots.
- Added a private auto-scalp worker that consumes only raw cTrader M1/M5/M15
  OHLC and live spot data, publishes Redis execution candidates, and has no
  scanner, forming-signal, Market Map, or Telegram dependency.

- Added lenient trailing setup-tag parsing, setup metadata in manual-signal
  confirmations, owner-only `/trade_untagged` backfill listings, and absolute
  `id:<db_id>` targeting for `/trade_tag`.
- Introduced this changelog and the repository rule requiring future changes to
  update it.
- Added deterministic significant-swing trendlines, diagonal reaction anchors,
  trendline confluence scoring, and trendline break-and-retest detection.
- Added the Box Breakout setup for accepted consolidation escapes, including
  displacement/two-close acceptance, edge retests, measured moves, and coil
  scoring.
- Added trendline, coil-contraction, breakout-buffer, acceptance-bar, and
  breakout-age configuration knobs.
- Added the two-sided Market Map assembler and monospace renderer, with scored
  zone tiers, bare levels, trendlines, breakout-retest pivots, human rounding,
  display merging, and per-side caps.
- Added owner-only `/trade_map`, guarded session-open Market Map DMs, scanner
  alert map references, gate-report map counts, and Market Map configuration
  knobs.
- Added the Market Map fallback ladder for spent zones, swept session levels,
  and round numbers so both trade sides retain actionable references.
- Added validated near-price SCALP range-edge rails to Market Map renders and
  scanner alerts, with a configurable display radius.
- Added deterministic Range Edge Scalp detection for both sides of local
  ranges, using repeated touch episodes, wick rejection, breakout invalidation,
  edge confirmation, EQ/opposing-edge targets, and shared Market Map rails.
- Added Range Edge Scalp configuration and scanner telemetry for barrier counts,
  active range quality, and live edge-touch state.
- Added a three-state market regime classifier (chop/trend/breakout) for
  ApexVoid Algo telemetry and private strategy context.
- Added trend-pullback and breakout-continuation entry modes reusing the
  existing price-action toolkit (swings, structure, displacement/zones,
  session liquidity), plus level-anchored target selection with
  spacing/de-dup rules and a fixed-ladder fallback.
- Added box-breakout as a tradeable setup instead of purely informational
  bookkeeping: an accepted, still-fresh box break now opens a position
  against the opposite box edge.
- Added 24h chop/trend/breakout share instrumentation on `/auto_status` and
  a one-shot owner DM when the chop share looks mistuned.
- Added the `AUTO_TRADE_TREND_ENABLED` kill switch (default off) and the C#
  `AUTO_TRADE_TREND_STOP_MIN_PIPS`/`AUTO_TRADE_TREND_STOP_MAX_PIPS`
  structure-stop band for trend-family candidates.

### Changed

- Raised the autonomous range-scalp minimum stop from 15 to 30 pips and added
  a 0.15 ATR swept-wick clearance floor. Manual stops retain owner precedence:
  opposing-zone protection may widen and notify, but never tighten them.
- Broker execution events now persist their `algo_auto`/`algo_manual` stream
  at fill time; watcher runner telemetry replies to the engine TP thread for
  algo-armed manual signals.

- The notify-only price watcher now reads closed M1 bars from ctrader-feed's
  Redis window as its primary source instead of polling Tiingo. Tiingo
  remains as a fallback for a single tick when the ctrader-feed bar is
  missing or older than `WATCHER_CTRADER_STALE_SECONDS` (default 180s); the
  watcher now runs even without `TIINGO_API_KEY` set, it just has no
  fallback for a gap in that case.
- Scanner detector output now owns strategy selection. The Algo worker no
  longer re-confirms a matched setup with a second M1/M5 or Market Map gate,
  and private strategies select the higher-confluence match instead of using a
  regime label as a global veto.

### Fixed

- Fixed the Market Map strategy deadlock where a collapsed zone could become
  the reported nearest target even though the same loop would never execute
  it. Degenerate geometry is now rejected by ATR/absolute minimum width,
  counted and warned; unreachable zones produce an honest distance-limit
  reason instead of waiting indefinitely for a touch.
- Fixed three manual `/algo` execution gaps found from live cards: (1) a
  broker-confirmed TP hit rendered as a bare "booked X% · +N pips" with no
  indication of which configured target fired, unlike the watcher-driven
  `TPn hit` label a regular manual signal gets — `manual_execution.py` now
  threads the already-resolved target ordinal through to `render_result`,
  which prefixes both partial and final-close cards with `TPn`. (2) the
  owner got a duplicate "🤖 ApexVoid Algo" DM for every take_profit/
  stop_moved/position_closed event on a manual-algo position, on top of
  the VIP/public channel card the signal already gets — `take_profit`/
  `stop_moved`/`position_closed` reuse the same event types the autonomous
  engines use and weren't filtered by `setup`, unlike the `opened` event
  which already used a distinct type for this reason; `_deliver_auto_trade_
  event` now skips any event with `setup == "Manual Algo"` outright. (3) on
  larger manual-algo positions (table/risk sizing > 0.13 lots) the first
  partial booking scaled up proportionally with account size instead of
  staying a consistent size; `VolumePlanner.FixFirstLegVolume` now pins the
  first leg to ~0.05 lots and redistributes the remainder evenly across the
  rest when total volume exceeds that threshold.
- Fixed `reconcile_opposing` over-trimming the zone map (regression from
  PR #89, live 22-23 Jul 2026 incident: zero `SETUP FORMING` cards for 6+
  hours). The original implementation treated any nonzero overlap between
  opposing supply/demand zones as a conflict and re-compared already-trimmed
  zones on every pass, so on dense M5 FVG output the cascade could empty the
  map. Opposing overlap now requires the same overlap-*ratio* bar as
  same-side merging (`ZONE_RECONCILE_OVERLAP = 0.5`, full containment still
  scores 1.0), each zone can be a trim *target* at most once per call, and a
  circuit breaker (`ZONE_RECONCILE_MAX_FRACTION = 0.20`, evaluated only once
  there are at least 5 input zones) discards the whole pass and returns the
  input unchanged — logging a warning and incrementing
  `auto_trade:zone_reconcile_aborted:{symbol}` — instead of letting a
  runaway cascade strip the map further. Added `auto_trade:zone_dropped:
  {symbol}` alongside the existing `auto_trade:zone_reconciled:{symbol}`
  counter, and a debug/info summary log line per call
  (`zone reconcile: in=.. trimmed=.. dropped=.. out=..`). Mitigated live via
  `AUTO_TRADE_ZONE_RECONCILE_ENABLED=false`; this PR ships with the flag
  still `false` and re-enabling is a separate follow-up step.
- Fixed range-scalp stops being placed inside the sweep wick, including an
  explicit `stop_exceeds_envelope_after_wick` rejection and counter when the
  safe stop cannot fit the configured risk envelope.
- Fixed duplicate `/algo` TP accounting and announcements: the engine owns
  broker TP fills and booked percentages, while the watcher only reports
  subsequent runner extension until the position closes.

- Box-scalp (both the private gate's own candidates and the scanner-bridge
  `Range Edge Scalp` match, labeled "Range Box Scalp") no longer fires
  outside the `chop` regime. This mean-reversion mutual-exclusion guard
  existed when the regime classifier first shipped but was silently dropped
  once scanner strategy-match selection landed ("private strategies select
  the higher-confluence match instead of using a regime label as a global
  veto"), so a box-labeled trade could fire straight into an active trend.
  Fixes a 22 Jul incident where a Range Edge Scalp BUY filled at the bottom
  of a sharp post-rally pullback and was stopped within a minute. Other
  scanner strategies (Box Breakout, Liquidity Sweep, Mapped Zone Reaction)
  are trend/breakout-appropriate by design and stay ungated. `/auto_status`
  telemetry (`selected_strategy`) now agrees with what actually publishes.
- Added an opposing-barrier veto (`AUTO_TRADE_OPPOSING_BARRIER_VETO_ENABLED`)
  for HTF supply/demand zones and round-number/reaction key levels sitting
  just ahead of an entry, and wired it into `_publish_strategy_match` (the
  scanner-bridge path), which previously had no opposing-zone check of any
  kind — the existing `AUTO_TRADE_HTF_VETO_ENABLED` check only protects the
  zone a trade retests *from*, not what could cap the move ahead of it.
  Fixes a 22 Jul incident where a Box Breakout BUY filled straight into an
  untested round-number supply level with nothing checking for it.
- Connected structural Market Map zones to an executable `Mapped Zone
  Reaction` strategy: Algo now evaluates M1 touches/rejections with
  M5/M15/M30 context instead of showing a valid map level while producing no
  strategy candidate. Round-number display fallbacks remain non-executable.
- Reworked `/auto_status` around strategy selection: it no longer labels the
  private Range Box strategy as a global gate, and now shows the selected
  strategy/source, scanner M5 result, private-strategy states, execution state,
  and current regime explicitly as telemetry only.
- Fixed `Range Edge Scalp` being modeled as a confirmation regime that could
  suppress otherwise valid scanner strategies. It is now one executable
  strategy alongside the other detector matches.

- Re-anchored the equity sizing table to `$200-$900 -> 0.02-0.06`,
  `$1,000-$2,000 -> 0.09-0.15`, and `$3,000-$5,000 -> 0.25-0.30`, holding
  `0.06` and `0.15` across the intervening gaps with intentional jumps at
  `$1,000` and `$3,000`; sizing selection is now explicit through
  `AUTO_TRADE_SIZING_MODE`, whose code default preserves the previous `min`
  behavior while deployment uses `table`.
- Enabled deployment zone-fill laddering with a `0.09`-lot minimum guard;
  smaller plans record the reason and use the existing single-entry path.
  Deployment keeps the recently raised `BE+6` buffer.
- At a `$2,072.02` balance and 65-pip stop, deployment table sizing changes
  per-trade risk from about `$39` (`1.9%`) to `$97.50` (`4.7%`). P&L across the
  eventual deploy timestamp is therefore not directly comparable; record that
  timestamp when this release reaches the VPS.
- Deployment configuration now protects positions at `BE+6` pips instead of
  `BE+3`; the engine's code fallback remains unchanged.
- cTrader token state now persists access-token expiry, reports its serving
  tier at startup, and requires `--yes-i-know` before token-cache reset.
- Auto-trade pip size is now configuration-owned (`0.1` for XAUUSD) instead of
  broker-derived, with a startup invariant across pip size, 100 oz contract
  size, and pip value per lot; the trend-stop maximum is now 65 pips to match
  the existing 6.5-price risk envelope.
- Switched the demo auto-trade account from Fusion Markets to FP Markets;
  `AUTO_TRADE_EXPECTED_BROKER` default moved from `Fusion` to `fpmarkets`
  (matches the `fpmarketssc` broker string cTrader reports). Credentials
  rotated in the deploy vault, not in this repo. Also switched the
  `/auto_status` and event-card icon from ⚡ to 🤖 for ApexVoid Algo.
- Scale-in/pyramiding is now restricted to the trend regime; an add
  candidate whose `regime` is not `"trend"` is rejected before the
  existing scale-in trigger checks run.
- Range-box candidates now require flat XAU exposure, bypass scale-in and
  planned zone-fill, and use one broker-valid 100% target; legacy executor
  target plans remain unchanged.
- Removed the six-trade daily ceiling from ApexVoid Algo; qualified box cycles
  remain unlimited until box invalidation or another safety gate blocks entry.
- Initial and add sizing now use `min(risk-based, equity-table)` from realised
  balance; the single-position guard is now a lifetime tranche-count limit,
  and initial/add stops share the same 15-65 pip structure-stop planner.
- Auto-trade trailing now holds the existing stop after TP2, moves it to TP1
  only after TP3, and moves it to TP2 after TP4 so the runner is not tightened
  one target too early.
- Auto-trade position size now follows the operator-defined balance schedule
  from `$200 -> 0.02` through `$5,000 -> 0.30`, floored to `0.01` lots.
  Low-volume plans close `0.02` at TP1/TP3, `0.03` through TP3, and `0.04`
  through TP4 instead of rejecting every position below five volume steps.
- Auto-trade configuration failures now disable only the executor for the
  current process, while distinct transient failures may retry on the next feed
  session and all startup faults publish a deduplicated operator event.
- Replaced scanner-fed auto entries with an independent `Auto Range Scalp`
  gate: M5/M15 build role-aware rails, M1 confirms rejection, active adverse M5
  momentum is blocked, entry drift is capped at 10 pips, and the nearest
  opposite-role rail must leave at least 30 pips of room.
- Added a broker-valid `0.08`-lot tier for demo balances from `$500` to `$999`,
  so a drawdown below `$1,000` does not permanently disable the executor.
- Increased two-sided range-scalp sensitivity with a longer local window,
  two-touch scored barriers, wider entry tolerance, and strict wick-rejection
  confirmation as an alternative to micro-CHoCH.

- Shared the conservative `rr_entry` and `pips_between` trade-math convention
  between entry cards and watcher accounting; SL/TP alerts now distinguish the
  booked fill from a materially farther bar extreme.
- Label Market Map SCALP rails as explicit `🟢 BUY` or `🔴 SELL` actions instead
  of positional arrows, including scanner-alert rail references.
- Evaluate automatic Market Maps once per configurable 60-minute bucket instead
  of only at session boundaries; materially unchanged boards remain suppressed.
- Restrict actionable SCALP output to the validated `ScalpRange` support and
  resistance pair; internal micro swings, round numbers, and standalone
  trendlines no longer receive misleading `BUY`/`SELL` labels.
- Reorganized `webhook/app/` from a flat module layout into `core/`,
  `persistence/`, `bot/`, `signals/`, `analysis/`, and `autotrade/`
  subpackages with no runtime behavior change; also fixed stale repo-name
  and branch references in the docs and swapped the SQLite-era backup
  procedure for a Postgres `pg_dump`/`psql` one.
- Renamed `webhook/` to `telegram-bot/` (it hasn't hosted a webhook since the
  bot moved to long-polling) and `ctrader-feed/` to `ctrader-engine/` (it has
  always run both the market-data feed and demo auto-trade execution off one
  cTrader session, not just a feed). Directory names, the compose service
  key, and CI build contexts moved.
- Renamed the published `apexvoid-ctrader-feed` Docker Hub image/container to
  `apexvoid-ctrader-engine` to match. The next deploy's `docker compose up
  --remove-orphans` (run by `ansible-library`'s `deploy_image` role) removes
  the old `apexvoid-ctrader-feed` container automatically since the compose
  project name is unchanged and only the service key moved — no manual VPS
  cleanup needed. `ansible-library`/`action-library` were checked: both are
  fully parameterized by this repo's own templates and needed no changes,
  aside from a stale `ctrader-feed` mention in a comment.
  `apexvoid-trading-bot` (the Telegram bot image) is unchanged.

### Fixed

- Watcher TP alerts now always book the configured TP level even when a candle
  opens or runs far beyond it; ApexVoid Algo reply cards no longer expose
  broker position IDs, and full-TP cards include the realized trade result
  without a duplicate technical group-result reply.
- Block false market-chased box breakouts unless closed M1 bars are continuous,
  the break receives a directional edge retest, and at least 35 pips remain to
  the nearest pre-break M1/M5/M15 barrier; nearby barriers now join the target
  ladder instead of being skipped in favor of distant levels. Room and targets
  are measured from the fresh execution spot rather than the prior bar close.
- Disable trend-continuation chase entries by default; the auto-scalp engine
  now waits for a pullback to the broken level before considering execution.
- Dedicated signal-bot scanner and auto-trade events now remain owner-DM-only;
  `SIGNAL_PUBLIC_CHANNEL_ID` is reserved for manual general-bot broadcasts.
- Auto-trade Telegram cursors now advance only after owner delivery succeeds,
  preventing transient DM failures from silently dropping an event.

- Fixed a 10x pip-unit mismatch that blocked every auto-trade candidate on FP
  Markets (`pipPosition=2`); brokers reporting `pipPosition=1` were unaffected.
- Startup recovery from a rejected cTrader access token no longer sends a
  duplicate account-authorization request after refresh already authorized the
  channel, avoiding the `ALREADY_LOGGED_IN` reconnect loop.
- cTrader token rotation now re-authorizes the configured trading account with
  the new access token before releasing the request lock; reconcile retries one
  lost-account-auth response, and refresh failures force a clean feed reconnect.
- Auto-trade session cleanup is now serialized with spot processing so a queued
  tick cannot race `_client` teardown and emit a secondary "session is not
  connected" fault.
- Fixed scale-in sizing that ignored the equity-table exposure ceiling and a
  worst-case rule that blocked valid adds; banked profit and trailed stops now
  contribute to a hard group loss-ceiling headroom without using floating
  equity.
- Cached cTrader refresh tokens no longer shadow a newly authorized `.env`
  token, which previously preserved stale account grants across restarts.
- Auto-trade startup and spot-processing faults no longer cancel the shared
  market-data session or trap the feed in a reconnect loop with no bars.
- Untyped Telegram forming cards and rendered Market Maps cannot create or
  suppress Algo candidates; scanner execution now uses only the explicit typed
  strategy-match contract, while the private worker remains independent.
- Auto Trader quote-gate failures such as stale prices, excessive spread, or
  entry drift now terminate the candidate and advance its Redis cursor instead
  of retrying the same candidate and spamming repeated owner error messages.
- Unexpected Auto Trader candidate failures now use a bounded retry delay and
  emit at most one owner error per candidate while recovery is attempted.
- Watcher SL accounting now treats fills anywhere inside the entry zone as
  breakeven, preserves signed profit for trailed stops, and only books a loss
  when the actual stop fill lands beyond the losing side of the zone.
- `watcher`: price ordinary SL/TP hits at the configured level instead of the
  bar extreme, while preserving honest open-gap fills; this removes inflated
  losses/profits and the midpoint-entry mismatch with the published card.
- Updated the reusable deploy-workflow reference and container source metadata
  for the GitHub username change to `st-mich43l`.
- Manual-signal setup tags are no longer silently dropped when written without
  the literal `/ setup` prefix, including slashless human-entered tags.
- Market Map: reject weak or ATR-distant zones, prevent key levels/trendlines
  from widening entry bands, and compact noisy tags in the owner render.
- Market Map: cap merged band width, remove same-side render overlap, deduplicate
  tags case-insensitively, and require genuine HTF confluence for MAJOR tiers.
- Route on-demand and session-open Market Maps through the dedicated scanner
  bot instead of the general signal-management bot.
- Register and poll owner-only `/trade_map` on the dedicated signal bot while
  retaining the same command on the general bot.
- Give the dedicated signal bot the same `/start` welcome and public
  channel/Knowledge Base links as the general bot.
- `ctrader-feed`: stamp live closed-bar close from the last in-period spot bid,
  with range clamping and an authoritative historical fallback when no spot is
  available; live trendbars without `deltaClose` no longer persist
  `close == low` and poison scanner structure/regime analysis.
- `ctrader-feed`: perform a full-window historical upsert on startup so every
  deployment repairs previously poisoned Redis bars; reconnect backfill remains
  incremental.
- `ctrader-feed`: warn when consecutive live bars keep closing at the same range
  extreme, controlled by `BAR_QUALITY_LOOKBACK` (default `6`).
- `watcher`: count a SELL whole-price TP as hit as soon as price enters that
  handle (for example, `4017.xx` now reaches TP `4017`).
- `watcher`: attach the owner Close/partial-close button to VIP SL-hit alerts
  and book those closes with negative pips instead of TP-style profit pips.

### Changed
- Break & Retest (`break_retest`) is rebuilt as v3. It now owns its breakout structures (an M5 key level
  of at least two clustered pivot touches, or a line through two pivots evaluated at each candle's own
  position, both built only from pivots confirmed before the break), accepts a break only after two
  closes beyond it by a buffer with a measured body, close strength and displacement, and requires a
  fresh retest strictly after the acceptance (inside 24 candles, rejected within 3, published for 2).
  The stop sits beyond the retest and the protected swing, is never tightened (a stop over the
  instrument cap is refused with `risk_exceeds_execution_envelope`), and the target is the nearest
  credible opposing swing with room. Replaces the Python-parity v2, which took the first retest after
  the latest break at any age (42 of 59 replayed setups were published more than 2 candles after their
  retest), carried a fixed 0.75 quality and unconditional evidence, tried trendlines before key
  levels, and put the stop inside the retest zone. `Quality.Overall` stays 0.75 so arbitration is
  unchanged; the measured quality is published in `Quality.Components`. Config: `break_retest` v3
  replaces `trendline_tolerance_atr`, `momentum_body_fraction`, `strict_premium_discount` and `target_r`
  with the parameters documented in `docs/strategies/break_retest.md`. `break_retest` leaves the
  detector-parity target list (the oracle golden is untouched). Replay of the committed captures: 59 v2
  setups, 22 v3 setups; their hypothetical outcome is not better (held-out mean R -0.73 over 17 fills
  against -0.23 over 47), so this is a technical correction with no improvement claim and its live
  enablement deserves review. The analysis engine needs a restart; no executor change.

## 2026-07-15

This baseline summarizes the production changes merged from 2026-07-10 through
2026-07-15.

### Added

- Added the in-repo cTrader Open API feed service with Redis OHLC and live spot
  ingestion, health reporting, token refresh persistence, and deployment
  wiring.
- Added the notify-only price-action scanner and its analysis toolkit, including
  market structure, dealing ranges, session levels, liquidity sweeps, zone
  scoring, and multi-timeframe context.
- Added chop-regime detection and the WAIT protocol: trend-continuation setups
  are muted in chop, while grade-A edge fades remain eligible.
- Added setup-agnostic zone-band deduplication to prevent different detectors
  from repeatedly alerting the same trade idea.
- Added a dedicated Telegram token option for scanner notifications.
- Added a public `/start` welcome message linking to `@apexvoidtrading` and the
  trading knowledge base.
- Added automatic daily cancellation of pending orders that were not filled on
  their signal day.

### Changed

- Improved scanner alert quality with tighter reachability, correct-side,
  freshness, zone-width, overlap, and confluence checks.
- Added session-range sweeps and zone-quality scoring to scanner setup ranking.
- Polished weekly performance recap output and removed obsolete WAE scanner
  gates.
- Capped chop-fade TP guidance at the opposite edge of the active range.

### Fixed

- Fixed cTrader trendbar and spot-price scaling before values are written to
  Redis.
- Added a spot plausibility guard so missing, non-finite, non-positive, or
  mis-scaled live prices fall back to the execution-timeframe close instead of
  silencing detection.
- Fixed cTrader feed subscription diagnostics, liveness reporting, and refresh
  token persistence.
- Fixed scanner silence when owner notifications are disabled by keeping the
  analysis status path active.
