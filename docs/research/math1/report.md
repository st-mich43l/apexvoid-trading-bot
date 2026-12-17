# PR-MATH1 noise calibration

Study of closed bars. ATR is the engine's ATR(14) of the same timeframe: `k_atr` is in Wilder ATR (the window strategies with `atr_length`), `k_atr_simple` in the simple ATR (the canonical series the zone strategies read). Bootstrap: 1000 resamples, 90% interval, seed 20261217. n < 100 is insufficient and falls back to the pooled value (named).

## Input

| symbol | timeframe | bars | first (UTC) | last (UTC) | ATR median pips | ATR p10-p90 pips | simple/Wilder ATR |
|---|---|---|---|---|---|---|---|
| EURUSD | H1 | 2330 | 2026-08-02 | 2026-12-15 | 10.1 | 7.4-14.5 | 0.992 |
| EURUSD | M15 | 7292 | 2026-09-01 | 2026-12-15 | 5.0 | 3.3-7.9 | 0.990 |
| EURUSD | M5 | 21876 | 2026-09-01 | 2026-12-15 | 2.7 | 1.6-4.7 | 0.984 |
| GBPJPY | H1 | 2330 | 2026-08-02 | 2026-12-15 | 23.8 | 16.6-33.8 | 0.990 |
| GBPJPY | M15 | 7292 | 2026-09-01 | 2026-12-15 | 12.1 | 8.4-18.2 | 0.994 |
| GBPJPY | M5 | 21873 | 2026-09-01 | 2026-12-15 | 6.7 | 4.2-10.8 | 0.981 |
| GBPUSD | H1 | 2330 | 2026-08-02 | 2026-12-15 | 12.3 | 9.6-15.8 | 0.993 |
| GBPUSD | M15 | 7292 | 2026-09-01 | 2026-12-15 | 6.1 | 4.2-9.1 | 0.989 |
| GBPUSD | M5 | 21874 | 2026-09-01 | 2026-12-15 | 3.4 | 2.0-5.4 | 0.987 |
| USDJPY | H1 | 2330 | 2026-08-02 | 2026-12-15 | 17.6 | 12.3-27.3 | 0.985 |
| USDJPY | M15 | 7291 | 2026-09-01 | 2026-12-15 | 8.6 | 5.6-14.2 | 0.988 |
| USDJPY | M5 | 21872 | 2026-09-01 | 2026-12-15 | 4.7 | 2.8-8.3 | 0.978 |
| XAU | H1 | 2226 | 2026-08-02 | 2026-12-15 | 171.4 | 134.8-221.5 | 0.987 |
| XAU | M15 | 6960 | 2026-09-01 | 2026-12-15 | 79.2 | 58.2-114.3 | 0.975 |
| XAU | M5 | 20879 | 2026-09-01 | 2026-12-15 | 43.3 | 29.0-70.5 | 0.977 |

## 1. Spread (sample of the spread at plan admission, demo account)

| symbol | n | median pips | p90 pips | median / ATR(M5) | p90 / ATR(M5) |
|---|---|---|---|---|---|
| EURUSD | 135 | 0.00 | 0.00 | 0.0000 | 0.0000 |
| GBPJPY | 173 | 1.00 | 1.40 | 0.1486 | 0.2080 |
| GBPUSD | 151 | 0.00 | 0.20 | 0.0000 | 0.0593 |
| USDJPY | 138 | 0.00 | 0.20 | 0.0000 | 0.0426 |
| XAU | 318 | 1.00 | 1.20 | 0.0231 | 0.0277 |

## 2. Penetration that held (stop buffer = q90)

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | stop_buffer_q50 | 0.336 | 0.278 - 0.418 | 149 |  | 0.360 | own |
| EURUSD | H1 | stop_buffer_q75 | 0.802 | 0.667 - 0.904 | 149 |  | 0.856 | own |
| EURUSD | H1 | stop_buffer_q90 | 1.543 | 1.177 - 1.798 | 149 |  | 1.502 | own |
| EURUSD | H1 | stop_buffer_q95 | 1.839 | 1.597 - 1.970 | 149 |  | 2.192 | own |
| EURUSD | M15 | stop_buffer_q50 | 0.289 | 0.247 - 0.342 | 433 |  | 0.297 | own |
| EURUSD | M15 | stop_buffer_q75 | 0.627 | 0.573 - 0.695 | 433 |  | 0.673 | own |
| EURUSD | M15 | stop_buffer_q90 | 1.214 | 1.083 - 1.371 | 433 |  | 1.334 | own |
| EURUSD | M15 | stop_buffer_q95 | 1.862 | 1.449 - 2.417 | 433 |  | 2.029 | own |
| EURUSD | M5 | stop_buffer_q50 | 0.294 | 0.266 - 0.326 | 1137 |  | 0.297 | own |
| EURUSD | M5 | stop_buffer_q75 | 0.612 | 0.576 - 0.638 | 1137 |  | 0.622 | own |
| EURUSD | M5 | stop_buffer_q90 | 1.068 | 0.995 - 1.145 | 1137 |  | 1.113 | own |
| EURUSD | M5 | stop_buffer_q95 | 1.482 | 1.302 - 1.688 | 1137 |  | 1.539 | own |
| GBPJPY | H1 | stop_buffer_q50 | 0.275 | 0.215 - 0.334 | 166 |  | 0.266 | own |
| GBPJPY | H1 | stop_buffer_q75 | 0.713 | 0.487 - 0.847 | 166 |  | 0.753 | own |
| GBPJPY | H1 | stop_buffer_q90 | 1.289 | 0.967 - 1.575 | 166 |  | 1.289 | own |
| GBPJPY | H1 | stop_buffer_q95 | 2.079 | 1.401 - 3.121 | 166 |  | 2.133 | own |
| GBPJPY | M15 | stop_buffer_q50 | 0.277 | 0.242 - 0.310 | 444 |  | 0.278 | own |
| GBPJPY | M15 | stop_buffer_q75 | 0.575 | 0.512 - 0.621 | 444 |  | 0.589 | own |
| GBPJPY | M15 | stop_buffer_q90 | 1.003 | 0.866 - 1.089 | 444 |  | 1.068 | own |
| GBPJPY | M15 | stop_buffer_q95 | 1.275 | 1.135 - 1.629 | 444 |  | 1.587 | own |
| GBPJPY | M5 | stop_buffer_q50 | 0.262 | 0.246 - 0.280 | 1253 |  | 0.266 | own |
| GBPJPY | M5 | stop_buffer_q75 | 0.553 | 0.520 - 0.592 | 1253 |  | 0.553 | own |
| GBPJPY | M5 | stop_buffer_q90 | 0.997 | 0.903 - 1.078 | 1253 |  | 0.992 | own |
| GBPJPY | M5 | stop_buffer_q95 | 1.478 | 1.306 - 1.655 | 1253 |  | 1.457 | own |
| GBPUSD | H1 | stop_buffer_q50 | 0.217 | 0.196 - 0.263 | 154 |  | 0.240 | own |
| GBPUSD | H1 | stop_buffer_q75 | 0.586 | 0.452 - 0.701 | 154 |  | 0.619 | own |
| GBPUSD | H1 | stop_buffer_q90 | 0.924 | 0.769 - 1.145 | 154 |  | 1.080 | own |
| GBPUSD | H1 | stop_buffer_q95 | 1.300 | 1.001 - 1.676 | 154 |  | 1.518 | own |
| GBPUSD | M15 | stop_buffer_q50 | 0.279 | 0.241 - 0.297 | 442 |  | 0.274 | own |
| GBPUSD | M15 | stop_buffer_q75 | 0.609 | 0.523 - 0.672 | 442 |  | 0.650 | own |
| GBPUSD | M15 | stop_buffer_q90 | 1.126 | 0.921 - 1.242 | 442 |  | 1.176 | own |
| GBPUSD | M15 | stop_buffer_q95 | 1.477 | 1.279 - 1.730 | 442 |  | 1.572 | own |
| GBPUSD | M5 | stop_buffer_q50 | 0.254 | 0.239 - 0.277 | 1155 |  | 0.258 | own |
| GBPUSD | M5 | stop_buffer_q75 | 0.531 | 0.499 - 0.567 | 1155 |  | 0.545 | own |
| GBPUSD | M5 | stop_buffer_q90 | 1.046 | 0.939 - 1.129 | 1155 |  | 0.986 | own |
| GBPUSD | M5 | stop_buffer_q95 | 1.461 | 1.318 - 1.645 | 1155 |  | 1.434 | own |
| USDJPY | H1 | stop_buffer_q50 | 0.295 | 0.270 - 0.369 | 152 |  | 0.304 | own |
| USDJPY | H1 | stop_buffer_q75 | 0.689 | 0.531 - 0.843 | 152 |  | 0.715 | own |
| USDJPY | H1 | stop_buffer_q90 | 1.365 | 1.073 - 1.568 | 152 |  | 1.394 | own |
| USDJPY | H1 | stop_buffer_q95 | 1.802 | 1.416 - 2.153 | 152 |  | 1.940 | own |
| USDJPY | M15 | stop_buffer_q50 | 0.296 | 0.271 - 0.336 | 467 |  | 0.318 | own |
| USDJPY | M15 | stop_buffer_q75 | 0.652 | 0.583 - 0.746 | 467 |  | 0.683 | own |
| USDJPY | M15 | stop_buffer_q90 | 1.152 | 1.025 - 1.411 | 467 |  | 1.234 | own |
| USDJPY | M15 | stop_buffer_q95 | 1.835 | 1.471 - 1.988 | 467 |  | 1.903 | own |
| USDJPY | M5 | stop_buffer_q50 | 0.300 | 0.287 - 0.319 | 1286 |  | 0.308 | own |
| USDJPY | M5 | stop_buffer_q75 | 0.632 | 0.595 - 0.674 | 1286 |  | 0.645 | own |
| USDJPY | M5 | stop_buffer_q90 | 1.141 | 1.068 - 1.221 | 1286 |  | 1.132 | own |
| USDJPY | M5 | stop_buffer_q95 | 1.796 | 1.512 - 1.967 | 1286 |  | 1.748 | own |
| XAU | H1 | stop_buffer_q50 | 0.349 | 0.316 - 0.439 | 136 |  | 0.364 | own |
| XAU | H1 | stop_buffer_q75 | 0.662 | 0.596 - 0.796 | 136 |  | 0.656 | own |
| XAU | H1 | stop_buffer_q90 | 1.035 | 0.846 - 1.241 | 136 |  | 1.082 | own |
| XAU | H1 | stop_buffer_q95 | 1.295 | 1.096 - 1.678 | 136 |  | 1.384 | own |
| XAU | M15 | stop_buffer_q50 | 0.373 | 0.328 - 0.414 | 447 |  | 0.395 | own |
| XAU | M15 | stop_buffer_q75 | 0.710 | 0.658 - 0.811 | 447 |  | 0.779 | own |
| XAU | M15 | stop_buffer_q90 | 1.326 | 1.172 - 1.484 | 447 |  | 1.399 | own |
| XAU | M15 | stop_buffer_q95 | 1.875 | 1.619 - 2.165 | 447 |  | 2.059 | own |
| XAU | M5 | stop_buffer_q50 | 0.270 | 0.247 - 0.291 | 1173 |  | 0.272 | own |
| XAU | M5 | stop_buffer_q75 | 0.557 | 0.531 - 0.599 | 1173 |  | 0.565 | own |
| XAU | M5 | stop_buffer_q90 | 0.966 | 0.913 - 1.068 | 1173 |  | 0.980 | own |
| XAU | M5 | stop_buffer_q95 | 1.347 | 1.238 - 1.407 | 1173 |  | 1.361 | own |

## 3. Real break (close beyond the level, Youden J)

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | break_close | 0.444 | 0.299 - 0.878 | 746 | 0.580 | 0.938 | own |
| EURUSD | M15 | break_close | 0.512 | 0.356 - 0.857 | 2702 | 0.593 | 0.658 | own |
| EURUSD | M5 | break_close | 0.474 | 0.384 - 0.731 | 7757 | 0.570 | 0.360 | own |
| GBPJPY | H1 | break_close | 0.679 | 0.436 - 1.018 | 802 | 0.578 | 0.598 | own |
| GBPJPY | M15 | break_close | 0.353 | 0.308 - 0.986 | 2736 | 0.549 | 0.581 | own |
| GBPJPY | M5 | break_close | 0.727 | 0.511 - 0.885 | 8523 | 0.544 | 0.673 | own |
| GBPUSD | H1 | break_close | 0.576 | 0.439 - 0.924 | 821 | 0.586 | 0.778 | own |
| GBPUSD | M15 | break_close | 0.802 | 0.386 - 0.936 | 2805 | 0.581 | 0.416 | own |
| GBPUSD | M5 | break_close | 0.655 | 0.337 - 0.798 | 8103 | 0.537 | 0.626 | own |
| USDJPY | H1 | break_close | 1.289 | 0.418 - 1.606 | 891 | 0.570 | 1.048 | own |
| USDJPY | M15 | break_close | 0.449 | 0.361 - 0.688 | 2755 | 0.580 | 0.492 | own |
| USDJPY | M5 | break_close | 0.636 | 0.471 - 0.784 | 8378 | 0.554 | 0.581 | own |
| XAU | H1 | break_close | 1.082 | 0.287 - 1.276 | 794 | 0.593 | 1.105 | own |
| XAU | M15 | break_close | 0.568 | 0.409 - 0.847 | 2512 | 0.569 | 0.589 | own |
| XAU | M5 | break_close | 0.730 | 0.431 - 0.844 | 8242 | 0.558 | 0.663 | own |

## 4. Sweep that reversed

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | minimum_sweep | 0.274 | 0.274 - 0.399 | 422 | 0.566 | 0.336 | own |
| EURUSD | H1 | maximum_sweep | 1.604 | 1.294 - 1.810 | 198 |  | 1.673 | own |
| EURUSD | H1 | minimum_reclaim | 0.451 | 0.134 - 0.464 | 422 | 0.574 | 0.340 | own |
| EURUSD | M15 | minimum_sweep | 0.105 | 0.079 - 0.196 | 1386 | 0.524 | 0.158 | own |
| EURUSD | M15 | maximum_sweep | 1.489 | 1.383 - 1.846 | 671 |  | 1.751 | own |
| EURUSD | M15 | minimum_reclaim | 0.252 | 0.160 - 0.298 | 1386 | 0.548 | 0.227 | own |
| EURUSD | M5 | minimum_sweep | 0.296 | 0.142 - 0.443 | 3830 | 0.563 | 0.285 | own |
| EURUSD | M5 | maximum_sweep | 1.349 | 1.305 - 1.510 | 1691 |  | 1.414 | own |
| EURUSD | M5 | minimum_reclaim | 0.107 | 0.098 - 0.257 | 3830 | 0.545 | 0.122 | own |
| GBPJPY | H1 | minimum_sweep | 0.300 | 0.159 - 0.713 | 470 | 0.578 | 0.265 | own |
| GBPJPY | H1 | maximum_sweep | 1.421 | 1.209 - 1.744 | 223 |  | 1.560 | own |
| GBPJPY | H1 | minimum_reclaim | 0.362 | 0.104 - 0.584 | 470 | 0.552 | 0.210 | own |
| GBPJPY | M15 | minimum_sweep | 0.161 | 0.160 - 0.497 | 1448 | 0.563 | 0.303 | own |
| GBPJPY | M15 | maximum_sweep | 1.457 | 1.223 - 1.763 | 669 |  | 1.596 | own |
| GBPJPY | M15 | minimum_reclaim | 0.185 | 0.138 - 0.565 | 1448 | 0.537 | 0.220 | own |
| GBPJPY | M5 | minimum_sweep | 0.229 | 0.129 - 0.324 | 4223 | 0.552 | 0.282 | own |
| GBPJPY | M5 | maximum_sweep | 1.342 | 1.239 - 1.474 | 1899 |  | 1.346 | own |
| GBPJPY | M5 | minimum_reclaim | 0.248 | 0.117 - 0.314 | 4223 | 0.553 | 0.299 | own |
| GBPUSD | H1 | minimum_sweep | 0.033 | 0.026 - 0.110 | 461 | 0.452 | 0.091 | own |
| GBPUSD | H1 | maximum_sweep | 1.030 | 0.812 - 1.187 | 210 |  | 1.146 | own |
| GBPUSD | H1 | minimum_reclaim | 0.074 | 0.011 - 0.346 | 461 | 0.458 | 0.083 | own |
| GBPUSD | M15 | minimum_sweep | 0.386 | 0.068 - 0.401 | 1423 | 0.534 | 0.410 | own |
| GBPUSD | M15 | maximum_sweep | 1.351 | 1.248 - 1.437 | 645 |  | 1.434 | own |
| GBPUSD | M15 | minimum_reclaim | 0.253 | 0.181 - 0.562 | 1423 | 0.557 | 0.257 | own |
| GBPUSD | M5 | minimum_sweep | 0.340 | 0.061 - 0.426 | 3915 | 0.525 | 0.345 | own |
| GBPUSD | M5 | maximum_sweep | 1.316 | 1.253 - 1.448 | 1686 |  | 1.337 | own |
| GBPUSD | M5 | minimum_reclaim | 0.114 | 0.104 - 0.337 | 3915 | 0.554 | 0.298 | own |
| USDJPY | H1 | minimum_sweep | 0.255 | 0.103 - 0.401 | 454 | 0.560 | 0.361 | own |
| USDJPY | H1 | maximum_sweep | 1.825 | 1.415 - 2.153 | 224 |  | 1.979 | own |
| USDJPY | H1 | minimum_reclaim | 0.623 | 0.161 - 0.652 | 454 | 0.568 | 0.443 | own |
| USDJPY | M15 | minimum_sweep | 0.248 | 0.095 - 0.462 | 1399 | 0.548 | 0.251 | own |
| USDJPY | M15 | maximum_sweep | 1.602 | 1.389 - 1.762 | 637 |  | 1.716 | own |
| USDJPY | M15 | minimum_reclaim | 0.598 | 0.153 - 0.692 | 1399 | 0.558 | 0.591 | own |
| USDJPY | M5 | minimum_sweep | 0.114 | 0.112 - 0.246 | 4081 | 0.538 | 0.146 | own |
| USDJPY | M5 | maximum_sweep | 1.453 | 1.348 - 1.642 | 1855 |  | 1.540 | own |
| USDJPY | M5 | minimum_reclaim | 0.308 | 0.184 - 0.382 | 4081 | 0.557 | 0.234 | own |
| XAU | H1 | minimum_sweep | 0.194 | 0.150 - 0.613 | 425 | 0.545 | 0.184 | own |
| XAU | H1 | maximum_sweep | 1.281 | 1.136 - 1.445 | 196 |  | 1.380 | own |
| XAU | H1 | minimum_reclaim | 0.321 | 0.086 - 0.398 | 425 | 0.497 | 0.347 | own |
| XAU | M15 | minimum_sweep | 0.087 | 0.083 - 0.330 | 1364 | 0.558 | 0.086 | own |
| XAU | M15 | maximum_sweep | 1.643 | 1.441 - 1.854 | 646 |  | 1.704 | own |
| XAU | M15 | minimum_reclaim | 0.201 | 0.170 - 0.353 | 1364 | 0.549 | 0.219 | own |
| XAU | M5 | minimum_sweep | 0.271 | 0.163 - 0.299 | 4033 | 0.565 | 0.260 | own |
| XAU | M5 | maximum_sweep | 1.425 | 1.367 - 1.521 | 1826 |  | 1.458 | own |
| XAU | M5 | minimum_reclaim | 0.179 | 0.129 - 0.350 | 4033 | 0.566 | 0.183 | own |

## 5. Retest touch tolerance (q75 miss of the retests that worked)

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | retest_touch | 0.777 | 0.724 - 0.815 | 169 |  | 0.751 | own |
| EURUSD | M15 | retest_touch | 0.816 | 0.795 - 0.842 | 614 |  | 0.789 | own |
| EURUSD | M5 | retest_touch | 0.812 | 0.797 - 0.822 | 1802 |  | 0.769 | own |
| GBPJPY | H1 | retest_touch | 0.767 | 0.735 - 0.808 | 204 |  | 0.749 | own |
| GBPJPY | M15 | retest_touch | 0.811 | 0.786 - 0.832 | 702 |  | 0.762 | own |
| GBPJPY | M5 | retest_touch | 0.792 | 0.777 - 0.812 | 2001 |  | 0.774 | own |
| GBPUSD | H1 | retest_touch | 0.715 | 0.689 - 0.783 | 217 |  | 0.697 | own |
| GBPUSD | M15 | retest_touch | 0.787 | 0.765 - 0.821 | 660 |  | 0.733 | own |
| GBPUSD | M5 | retest_touch | 0.821 | 0.809 - 0.838 | 1784 |  | 0.799 | own |
| USDJPY | H1 | retest_touch | 0.744 | 0.669 - 0.780 | 195 |  | 0.681 | own |
| USDJPY | M15 | retest_touch | 0.780 | 0.749 - 0.798 | 730 |  | 0.724 | own |
| USDJPY | M5 | retest_touch | 0.781 | 0.769 - 0.798 | 1991 |  | 0.754 | own |
| XAU | H1 | retest_touch | 0.789 | 0.729 - 0.838 | 177 |  | 0.761 | own |
| XAU | M15 | retest_touch | 0.788 | 0.768 - 0.815 | 606 |  | 0.750 | own |
| XAU | M5 | retest_touch | 0.789 | 0.773 - 0.804 | 1887 |  | 0.751 | own |

## 6. Level cluster tolerance (q75)

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | level_cluster | 0.778 | 0.599 - 0.910 | 219 |  | 0.732 | pooled (FX pairs H1) |
| EURUSD | M15 | level_cluster | 0.895 | 0.721 - 1.064 | 154 |  | 0.887 | own |
| EURUSD | M5 | level_cluster | 0.818 | 0.739 - 0.952 | 463 |  | 0.861 | own |
| GBPJPY | H1 | level_cluster | 0.778 | 0.602 - 0.911 | 219 |  | 0.732 | pooled (FX pairs H1) |
| GBPJPY | M15 | level_cluster | 0.668 | 0.526 - 0.771 | 183 |  | 0.679 | own |
| GBPJPY | M5 | level_cluster | 0.777 | 0.709 - 0.926 | 529 |  | 0.841 | own |
| GBPUSD | H1 | level_cluster | 0.778 | 0.595 - 0.910 | 219 |  | 0.732 | pooled (FX pairs H1) |
| GBPUSD | M15 | level_cluster | 0.893 | 0.782 - 1.043 | 198 |  | 0.911 | own |
| GBPUSD | M5 | level_cluster | 0.944 | 0.815 - 1.071 | 514 |  | 0.976 | own |
| USDJPY | H1 | level_cluster | 0.778 | 0.605 - 0.928 | 219 |  | 0.732 | pooled (FX pairs H1) |
| USDJPY | M15 | level_cluster | 0.792 | 0.672 - 1.009 | 176 |  | 0.898 | own |
| USDJPY | M5 | level_cluster | 0.945 | 0.837 - 1.058 | 468 |  | 0.974 | own |
| XAU | H1 | level_cluster | 0.892 | 0.818 - 0.971 | 618 |  | 0.881 | pooled (XAU M5+M15+H1) |
| XAU | M15 | level_cluster | 0.834 | 0.686 - 0.980 | 136 |  | 0.838 | own |
| XAU | M5 | level_cluster | 0.906 | 0.818 - 0.984 | 447 |  | 0.921 | own |

## 7. FVG / iFVG gap

| symbol | tf | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | method |
|---|---|---|---|---|---|---|---|---|
| EURUSD | H1 | fvg_minimum_gap | 0.167 | 0.115 - 0.199 | 395 | 0.523 | 0.206 | own |
| EURUSD | H1 | fvg_width_cap | 0.728 | 0.682 - 0.836 | 267 |  | 0.788 | own |
| EURUSD | M15 | fvg_minimum_gap | 0.140 | 0.129 - 0.256 | 1502 | 0.548 | 0.186 | own |
| EURUSD | M15 | fvg_width_cap | 0.822 | 0.790 - 0.869 | 992 |  | 0.846 | own |
| EURUSD | M5 | fvg_minimum_gap | 0.169 | 0.131 - 0.211 | 4688 | 0.517 | 0.137 | own |
| EURUSD | M5 | fvg_width_cap | 0.864 | 0.835 - 0.900 | 3073 |  | 0.892 | own |
| GBPJPY | H1 | fvg_minimum_gap | 0.251 | 0.037 - 0.251 | 406 | 0.533 | 0.230 | own |
| GBPJPY | H1 | fvg_width_cap | 0.861 | 0.740 - 0.953 | 263 |  | 0.946 | own |
| GBPJPY | M15 | fvg_minimum_gap | 0.207 | 0.048 - 0.287 | 1464 | 0.526 | 0.146 | own |
| GBPJPY | M15 | fvg_width_cap | 0.894 | 0.838 - 0.945 | 921 |  | 0.909 | own |
| GBPJPY | M5 | fvg_minimum_gap | 0.178 | 0.135 - 0.212 | 4425 | 0.538 | 0.212 | own |
| GBPJPY | M5 | fvg_width_cap | 0.845 | 0.811 - 0.881 | 2868 |  | 0.848 | own |
| GBPUSD | H1 | fvg_minimum_gap | 0.131 | 0.115 - 0.224 | 379 | 0.588 | 0.123 | own |
| GBPUSD | H1 | fvg_width_cap | 0.734 | 0.636 - 0.897 | 257 |  | 0.763 | own |
| GBPUSD | M15 | fvg_minimum_gap | 0.142 | 0.066 - 0.217 | 1459 | 0.531 | 0.139 | own |
| GBPUSD | M15 | fvg_width_cap | 0.825 | 0.771 - 0.865 | 934 |  | 0.820 | own |
| GBPUSD | M5 | fvg_minimum_gap | 0.169 | 0.111 - 0.208 | 4525 | 0.515 | 0.195 | own |
| GBPUSD | M5 | fvg_width_cap | 0.841 | 0.816 - 0.867 | 3055 |  | 0.858 | own |
| USDJPY | H1 | fvg_minimum_gap | 0.123 | 0.046 - 0.385 | 419 | 0.553 | 0.252 | own |
| USDJPY | H1 | fvg_width_cap | 0.916 | 0.822 - 0.964 | 282 |  | 0.889 | own |
| USDJPY | M15 | fvg_minimum_gap | 0.066 | 0.054 - 0.220 | 1441 | 0.485 | 0.108 | own |
| USDJPY | M15 | fvg_width_cap | 0.816 | 0.742 - 0.861 | 967 |  | 0.838 | own |
| USDJPY | M5 | fvg_minimum_gap | 0.140 | 0.133 - 0.223 | 4607 | 0.529 | 0.145 | own |
| USDJPY | M5 | fvg_width_cap | 0.854 | 0.831 - 0.882 | 3091 |  | 0.889 | own |
| XAU | H1 | fvg_minimum_gap | 0.144 | 0.111 - 0.252 | 411 | 0.542 | 0.156 | own |
| XAU | H1 | fvg_width_cap | 0.875 | 0.742 - 1.036 | 270 |  | 0.842 | own |
| XAU | M15 | fvg_minimum_gap | 0.219 | 0.104 - 0.337 | 1383 | 0.531 | 0.235 | own |
| XAU | M15 | fvg_width_cap | 0.772 | 0.740 - 0.832 | 910 |  | 0.813 | own |
| XAU | M5 | fvg_minimum_gap | 0.208 | 0.124 - 0.217 | 4486 | 0.550 | 0.191 | own |
| XAU | M5 | fvg_width_cap | 0.827 | 0.788 - 0.855 | 2840 |  | 0.857 | own |

## Pooled values (the configuration default) and the symbols whose own interval excludes them

| pool | key | k (Wilder ATR) | 90% interval | n | AUC | k (simple ATR) | symbol timeframes that differ (own interval excludes the pooled k) |
|---|---|---|---|---|---|---|---|
| M5 | stop_buffer_q50 | 0.277 | 0.267 - 0.286 | 6004 |  | 0.282 | GBPUSD M5, USDJPY M5 |
| M5 | stop_buffer_q75 | 0.582 | 0.564 - 0.598 | 6004 |  | 0.589 | GBPUSD M5, USDJPY M5 |
| M5 | stop_buffer_q90 | 1.050 | 1.013 - 1.094 | 6004 |  | 1.051 | USDJPY M5 |
| M5 | stop_buffer_q95 | 1.478 | 1.406 - 1.544 | 6004 |  | 1.491 | USDJPY M5, XAU M5 |
| M5 | break_close | 0.565 | 0.484 - 0.762 | 41003 | 0.553 | 0.624 |  |
| M5 | minimum_sweep | 0.163 | 0.147 - 0.299 | 20082 | 0.549 | 0.282 | XAU M5 |
| M5 | maximum_sweep | 1.385 | 1.347 - 1.437 | 8957 |  | 1.411 |  |
| M5 | minimum_reclaim | 0.271 | 0.119 - 0.313 | 20082 | 0.555 | 0.282 | EURUSD M5 |
| M5 | retest_touch | 0.801 | 0.794 - 0.807 | 9465 |  | 0.770 | GBPUSD M5, USDJPY M5 |
| M5 | level_cluster | 0.893 | 0.836 - 0.944 | 2421 |  | 0.923 |  |
| M5 | fvg_minimum_gap | 0.177 | 0.135 - 0.209 | 22731 | 0.531 | 0.141 |  |
| M5 | fvg_width_cap | 0.847 | 0.834 - 0.861 | 14927 |  | 0.871 |  |
| M15 | stop_buffer_q50 | 0.296 | 0.283 - 0.316 | 2233 |  | 0.308 | XAU M15 |
| M15 | stop_buffer_q75 | 0.633 | 0.601 - 0.665 | 2233 |  | 0.668 | GBPJPY M15, XAU M15 |
| M15 | stop_buffer_q90 | 1.144 | 1.101 - 1.218 | 2233 |  | 1.224 | GBPJPY M15, XAU M15 |
| M15 | stop_buffer_q95 | 1.687 | 1.579 - 1.854 | 2233 |  | 1.812 | GBPJPY M15 |
| M15 | break_close | 0.557 | 0.371 - 0.672 | 13510 | 0.574 | 0.588 |  |
| M15 | minimum_sweep | 0.164 | 0.111 - 0.325 | 7020 | 0.546 | 0.308 |  |
| M15 | maximum_sweep | 1.485 | 1.432 - 1.618 | 3268 |  | 1.651 | GBPUSD M15 |
| M15 | minimum_reclaim | 0.263 | 0.182 - 0.266 | 7020 | 0.550 | 0.221 |  |
| M15 | retest_touch | 0.797 | 0.788 - 0.808 | 3312 |  | 0.754 |  |
| M15 | level_cluster | 0.799 | 0.752 - 0.878 | 847 |  | 0.858 | GBPJPY M15 |
| M15 | fvg_minimum_gap | 0.208 | 0.142 - 0.220 | 7249 | 0.525 | 0.199 |  |
| M15 | fvg_width_cap | 0.828 | 0.802 - 0.847 | 4724 |  | 0.849 | GBPJPY M15 |
| H1 | stop_buffer_q50 | 0.296 | 0.274 - 0.329 | 757 |  | 0.311 | GBPUSD H1, XAU H1 |
| H1 | stop_buffer_q75 | 0.682 | 0.623 - 0.734 | 757 |  | 0.713 |  |
| H1 | stop_buffer_q90 | 1.210 | 1.139 - 1.339 | 757 |  | 1.314 | GBPUSD H1 |
| H1 | stop_buffer_q95 | 1.711 | 1.533 - 1.838 | 757 |  | 1.894 | GBPUSD H1, XAU H1 |
| H1 | break_close | 0.834 | 0.440 - 1.033 | 4054 | 0.581 | 1.047 |  |
| H1 | minimum_sweep | 0.185 | 0.113 - 0.399 | 2232 | 0.540 | 0.261 | EURUSD H1, GBPUSD H1 |
| H1 | maximum_sweep | 1.406 | 1.305 - 1.644 | 1051 |  | 1.496 | GBPUSD H1, USDJPY H1 |
| H1 | minimum_reclaim | 0.307 | 0.092 - 0.406 | 2232 | 0.528 | 0.343 |  |
| H1 | retest_touch | 0.761 | 0.733 - 0.779 | 962 |  | 0.721 |  |
| H1 | level_cluster | 0.797 | 0.612 - 0.948 | 254 |  | 0.805 | XAU H1 |
| H1 | fvg_minimum_gap | 0.131 | 0.128 - 0.218 | 2010 | 0.547 | 0.206 |  |
| H1 | fvg_width_cap | 0.840 | 0.786 - 0.888 | 1339 |  | 0.853 | EURUSD H1 |
| ALL | stop_buffer_q50 | 0.284 | 0.277 - 0.290 | 8994 |  | 0.289 |  |
| ALL | stop_buffer_q75 | 0.601 | 0.588 - 0.615 | 8994 |  | 0.617 |  |
| ALL | stop_buffer_q90 | 1.097 | 1.068 - 1.120 | 8994 |  | 1.118 |  |
| ALL | stop_buffer_q95 | 1.555 | 1.479 - 1.638 | 8994 |  | 1.603 |  |
| ALL | break_close | 0.559 | 0.506 - 0.758 | 58567 | 0.559 | 0.610 |  |
| ALL | minimum_sweep | 0.164 | 0.160 - 0.301 | 29334 | 0.548 | 0.176 |  |
| ALL | maximum_sweep | 1.424 | 1.385 - 1.462 | 13276 |  | 1.483 |  |
| ALL | minimum_reclaim | 0.266 | 0.184 - 0.271 | 29334 | 0.552 | 0.282 |  |
| ALL | retest_touch | 0.797 | 0.792 - 0.803 | 13739 |  | 0.763 |  |
| ALL | level_cluster | 0.865 | 0.822 - 0.897 | 3522 |  | 0.886 |  |
| ALL | fvg_minimum_gap | 0.210 | 0.136 - 0.210 | 31990 | 0.530 | 0.195 |  |
| ALL | fvg_width_cap | 0.842 | 0.833 - 0.853 | 20990 |  | 0.865 |  |

## Deferred check: held-penetration q90 by ATR tercile

If q90 in ATR rises or falls across the terciles, a volatility regime term would be worth its own PR; if it is flat, ATR already carries the scale.

| symbol | tf | low ATR | mid ATR | high ATR |
|---|---|---|---|---|
| EURUSD | H1 | 1.750 (n=50, ATR 7.3 pips) | 1.326 (n=50, ATR 9.9 pips) | 1.223 (n=49, ATR 12.9 pips) |
| EURUSD | M15 | 1.453 (n=145, ATR 3.4 pips) | 1.131 (n=144, ATR 4.9 pips) | 1.079 (n=144, ATR 6.6 pips) |
| EURUSD | M5 | 1.293 (n=379, ATR 1.7 pips) | 1.006 (n=379, ATR 2.7 pips) | 0.941 (n=379, ATR 4.0 pips) |
| GBPJPY | H1 | 2.375 (n=56, ATR 17.3 pips) | 1.076 (n=55, ATR 21.6 pips) | 0.851 (n=55, ATR 29.8 pips) |
| GBPJPY | M15 | 1.126 (n=148, ATR 9.1 pips) | 0.928 (n=148, ATR 11.7 pips) | 0.993 (n=148, ATR 15.6 pips) |
| GBPJPY | M5 | 1.206 (n=418, ATR 4.5 pips) | 0.813 (n=417, ATR 6.5 pips) | 0.896 (n=418, ATR 9.2 pips) |
| GBPUSD | H1 | 0.895 (n=52, ATR 10.0 pips) | 1.281 (n=51, ATR 12.0 pips) | 0.517 (n=51, ATR 14.7 pips) |
| GBPUSD | M15 | 0.991 (n=148, ATR 4.5 pips) | 1.458 (n=147, ATR 6.0 pips) | 0.881 (n=147, ATR 7.9 pips) |
| GBPUSD | M5 | 1.295 (n=385, ATR 2.2 pips) | 0.888 (n=385, ATR 3.3 pips) | 0.875 (n=385, ATR 4.7 pips) |
| USDJPY | H1 | 1.928 (n=51, ATR 12.9 pips) | 1.183 (n=50, ATR 17.1 pips) | 0.932 (n=51, ATR 24.0 pips) |
| USDJPY | M15 | 1.007 (n=156, ATR 6.5 pips) | 1.390 (n=155, ATR 8.7 pips) | 1.078 (n=156, ATR 12.8 pips) |
| USDJPY | M5 | 1.322 (n=429, ATR 3.0 pips) | 1.196 (n=428, ATR 4.5 pips) | 1.003 (n=429, ATR 6.8 pips) |
| XAU | H1 | 0.746 (n=46, ATR 142.1 pips) | 1.254 (n=47, ATR 164.2 pips) | 0.912 (n=43, ATR 187.4 pips) |
| XAU | M15 | 1.262 (n=150, ATR 62.9 pips) | 1.653 (n=148, ATR 78.0 pips) | 1.089 (n=149, ATR 97.1 pips) |
| XAU | M5 | 1.078 (n=391, ATR 31.3 pips) | 0.900 (n=391, ATR 42.2 pips) | 0.955 (n=391, ATR 60.4 pips) |
