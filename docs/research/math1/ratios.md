# PR-MATH1 section 3: do the hand-set ratios separate outcomes?

Report only; no value is changed. Gates opened on the same five captures (close strengths 0.4, confluence floors 1), candidates split by the value each measured.
Outcome: PAR1 simulation of the first fill of every thesis (1R-4R ladder 40/20/20/20, scalp book 2R/1R for range_scalp and impulse_retrace, break-even after 1R, 60 minute entry window).
Intervals are 95% bootstrap (2000 resamples). A value is recommended only where the mean-R intervals do not overlap.

## Close strength

| strategy | measure | at or above | n,win,mean at or above | n,win,mean below | verdict |
|---|---|---|---|---|---|
| break_retest | break_close_strength | 0.4 | n=355 win 50% [45,55] mean +0.06R [-0.08,+0.18] | n=0 (under 8) | too few |
| break_retest | break_close_strength | 0.5 | n=355 win 50% [45,55] mean +0.06R [-0.06,+0.18] | n=0 (under 8) | too few |
| break_retest | break_close_strength | 0.6 | n=342 win 51% [46,56] mean +0.07R [-0.06,+0.21] | n=13 win 46% [15,77] mean -0.38R [-0.70,-0.05] | no separation |
| break_retest | break_close_strength | 0.7 | n=321 win 51% [46,57] mean +0.08R [-0.05,+0.22] | n=34 win 41% [26,59] mean -0.20R [-0.56,+0.17] | no separation |
| break_retest | rejection_close_strength | 0.4 | n=355 win 50% [45,55] mean +0.06R [-0.06,+0.18] | n=0 (under 8) | too few |
| break_retest | rejection_close_strength | 0.5 | n=346 win 50% [45,55] mean +0.05R [-0.08,+0.17] | n=9 win 56% [22,89] mean +0.41R [-0.49,+1.31] | no separation |
| break_retest | rejection_close_strength | 0.6 | n=329 win 50% [44,54] mean +0.04R [-0.09,+0.18] | n=26 win 62% [42,81] mean +0.22R [-0.21,+0.65] | no separation |
| break_retest | rejection_close_strength | 0.7 | n=286 win 51% [45,57] mean +0.06R [-0.08,+0.20] | n=69 win 49% [38,61] mean +0.02R [-0.25,+0.31] | no separation |
| confluence_zone | rejection_close_strength | 0.4 | n=245 win 53% [47,59] mean +0.15R [-0.00,+0.30] | n=0 (under 8) | too few |
| confluence_zone | rejection_close_strength | 0.5 | n=214 win 51% [44,58] mean +0.13R [-0.04,+0.29] | n=31 win 65% [48,81] mean +0.33R [-0.06,+0.71] | no separation |
| confluence_zone | rejection_close_strength | 0.6 | n=194 win 52% [45,59] mean +0.12R [-0.05,+0.30] | n=51 win 59% [45,73] mean +0.28R [-0.06,+0.60] | no separation |
| confluence_zone | rejection_close_strength | 0.7 | n=159 win 49% [42,57] mean +0.05R [-0.13,+0.25] | n=86 win 60% [50,71] mean +0.34R [+0.07,+0.62] | no separation |
| crt | mss_close_strength | 0.4 | n=17 win 47% [24,71] mean -0.14R [-0.62,+0.40] | n=0 (under 8) | too few |
| crt | mss_close_strength | 0.5 | n=17 win 47% [24,71] mean -0.14R [-0.60,+0.38] | n=0 (under 8) | too few |
| crt | mss_close_strength | 0.6 | n=17 win 47% [24,71] mean -0.14R [-0.62,+0.42] | n=0 (under 8) | too few |
| crt | mss_close_strength | 0.7 | n=14 win 43% [21,71] mean -0.28R [-0.73,+0.24] | n=3 (under 8) | too few |
| ifvg | inversion_close_strength | 0.4 | n=287 win 49% [44,55] mean +0.04R [-0.09,+0.18] | n=0 (under 8) | too few |
| ifvg | inversion_close_strength | 0.5 | n=287 win 49% [44,55] mean +0.04R [-0.10,+0.19] | n=0 (under 8) | too few |
| ifvg | inversion_close_strength | 0.6 | n=280 win 50% [44,55] mean +0.05R [-0.10,+0.19] | n=7 (under 8) | too few |
| ifvg | inversion_close_strength | 0.7 | n=264 win 49% [43,55] mean +0.00R [-0.14,+0.15] | n=23 win 57% [35,78] mean +0.45R [-0.11,+1.01] | no separation |

round_number and asia_range publish no close-strength measure and trade a handful of setups: nothing to split.

## Confluence floor (strategies that publish `confluence_stars`)

| strategy | floor | stars at or above | stars below | verdict |
|---|---|---|---|---|
| break_retest | 1 | n=355 win 50% [45,55] mean +0.06R [-0.06,+0.18] | n=0 (under 8) | too few |
| break_retest | 2 | n=305 win 50% [44,56] mean +0.05R [-0.09,+0.19] | n=50 win 54% [40,68] mean +0.09R [-0.22,+0.42] | no separation |
| break_retest | 3 | n=153 win 51% [44,59] mean +0.07R [-0.13,+0.26] | n=202 win 50% [43,56] mean +0.05R [-0.11,+0.21] | no separation |
| confluence_zone | 1 | n=245 win 53% [47,59] mean +0.15R [-0.01,+0.31] | n=0 (under 8) | too few |
| confluence_zone | 2 | n=241 win 54% [47,60] mean +0.17R [+0.02,+0.31] | n=4 (under 8) | too few |
| confluence_zone | 3 | n=0 (under 8) | n=245 win 53% [47,60] mean +0.15R [-0.01,+0.31] | too few |
| ifvg | 1 | n=287 win 49% [44,55] mean +0.04R [-0.10,+0.18] | n=0 (under 8) | too few |
| ifvg | 2 | n=184 win 50% [43,57] mean +0.04R [-0.13,+0.21] | n=103 win 49% [39,58] mean +0.04R [-0.19,+0.29] | no separation |
| ifvg | 3 | n=70 win 54% [43,66] mean -0.04R [-0.27,+0.21] | n=217 win 48% [41,54] mean +0.07R [-0.11,+0.24] | no separation |

## Confluence floor of the zone strategies (nested replays: floor 1, 2 and 3)

| strategy | floor | candidates at floor | candidates below floor (the stars that floor removes) | verdict |
|---|---|---|---|---|
| supply | 2 | n=228 win 52% [46,59] mean +0.04R [-0.11,+0.20] | n=92 win 45% [35,54] mean -0.19R [-0.40,+0.02] | no separation |
| supply | 3 | n=33 win 64% [45,79] mean +0.17R [-0.18,+0.53] | n=195 win 50% [44,57] mean +0.02R [-0.14,+0.20] | no separation |
| demand | 2 | n=306 win 48% [43,54] mean -0.06R [-0.18,+0.07] | n=122 win 43% [34,52] mean -0.23R [-0.40,-0.04] | no separation |
| demand | 3 | n=44 win 41% [27,57] mean -0.24R [-0.54,+0.06] | n=263 win 50% [44,56] mean -0.02R [-0.15,+0.12] | no separation |
| order_block | 2 | n=316 win 52% [47,58] mean +0.03R [-0.09,+0.16] | n=15 win 20% [0,40] mean -0.76R [-1.03,-0.47] | ABOVE IS BETTER (intervals do not overlap) |
| order_block | 3 | n=85 win 52% [41,62] mean -0.04R [-0.26,+0.20] | n=234 win 52% [46,59] mean +0.05R [-0.09,+0.20] | no separation |
| fvg | 2 | n=386 win 52% [47,57] mean +0.01R [-0.11,+0.12] | n=232 win 46% [40,52] mean -0.12R [-0.26,+0.03] | no separation |
| fvg | 3 | n=48 win 44% [31,56] mean -0.25R [-0.51,+0.03] | n=338 win 53% [48,58] mean +0.04R [-0.08,+0.16] | no separation |

## minimum_facts (confluence_zone)

| facts at or above | n,win,mean | below | verdict |
|---|---|---|---|
| 2 | n=293 win 52% [46,58] mean +0.11R [-0.02,+0.26] | n=0 (under 8) | too few |
| 3 | n=0 (under 8) | n=293 win 52% [46,58] mean +0.11R [-0.03,+0.26] | too few |

## Recommendation

- order_block `confluence_floor` 2: ABOVE IS BETTER (intervals do not overlap)
