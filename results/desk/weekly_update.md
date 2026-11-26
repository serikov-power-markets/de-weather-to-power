# Renewable forecast performance, 4 weeks to 2026-09-30

## onshore

|                         |   nMAE % now |   nMAE % quarter before |   bias MW now |
|:------------------------|-------------:|------------------------:|--------------:|
| online combination      |         1.64 |                    1.63 |        -15.27 |
| TSO                     |         1.66 |                    1.65 |        -31.23 |
| boosting (ICON+ECMWF)   |         1.95 |                    1.91 |         63.95 |
| neural net (ICON+ECMWF) |         2.29 |                    2.27 |        235.13 |
| linear (ICON+ECMWF)     |         2.4  |                    2.29 |         90.89 |
| ICON only               |         2.6  |                    2.22 |         45.2  |

Best now: **online combination**. Largest deterioration: ICON only (+0.38 points). Worst day of the combination: 21 Sep.

## offshore

|                         |   nMAE % now |   nMAE % quarter before |   bias MW now |
|:------------------------|-------------:|------------------------:|--------------:|
| online combination      |         6.76 |                    4.51 |        463.97 |
| TSO                     |         6.76 |                    4.57 |        455.32 |
| boosting (ICON+ECMWF)   |         7.11 |                    5.51 |        399.76 |
| ICON only               |         7.49 |                    6.09 |        332.23 |
| neural net (ICON+ECMWF) |         7.6  |                    6.42 |        401.64 |
| linear (ICON+ECMWF)     |         7.68 |                    5.76 |        309.07 |

Best now: **online combination**. Largest deterioration: online combination (+2.25 points). Worst day of the combination: 21 Sep.

## solar

|                         |   nMAE % now |   nMAE % quarter before |   bias MW now |
|:------------------------|-------------:|------------------------:|--------------:|
| online combination      |         0.57 |                    0.74 |       -240.64 |
| TSO                     |         0.58 |                    0.75 |       -204.55 |
| boosting (ICON+ECMWF)   |         0.65 |                    0.79 |       -205.22 |
| ICON only               |         0.71 |                    0.91 |       -419.66 |
| neural net (ICON+ECMWF) |         0.8  |                    0.91 |       -481.12 |
| linear (ICON+ECMWF)     |         0.96 |                    1.2  |       -819.83 |

Best now: **online combination**. No provider deteriorated by more than 0.05 points. Worst day of the combination: 11 Sep.
