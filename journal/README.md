# Paper trading journal, German day-ahead auction

Simulation only: no orders are sent and no money is involved. Rule, risk limit and limits of the simulation are described in `src/wxpower/paper.py`.

| Delivery | Decided | MW | Blocks traded | P&L (EUR) | Cumulative | Price error (blocks) | Wind and solar error (GW) |
|---|---|---|---|---|---|---|---|
| 2026-11-27 | 2026-11-26T07:38 | 3.3 | 3 | 473 | 473 | 10.6 | -1.87 |
| 2026-11-29 | 2026-11-28T08:41 | 3.3 | 6 | -959 | -485 | 36.1 | -1.52 |
| 2026-11-30 | 2026-11-29T08:18 | 3.3 | 1 | 300 | -186 | 8.1 | 1.51 |
| 2026-12-01 | 2026-11-30T09:09 | 3.3 | 0 | 0 | -186 | 5.8 | 3.69 |
| 2026-12-02 | 2026-12-01T16:59 (late, not counted) | 3.3 | 5 | -1993 | -186 | 26.0 |  |
| 2026-12-03 | 2026-12-02T06:01 | 3.3 | 5 | 4475 | 4289 | 227.7 | 2.07 |
| 2026-12-04 | 2026-12-03T08:03 | 3.3 | 5 | 8816 | 13105 | 141.2 | 0.75 |
| 2026-12-05 | 2026-12-04T15:43 (late, not counted) | 3.3 | 2 | 336 | 13105 | 13.3 | 2.14 |
| 2026-12-06 | 2026-12-05T08:38 | 3.2 | 3 | 31 | 13136 | 9.2 | 1.89 |
| 2026-12-07 | 2026-12-06T08:25 | 3.2 | 5 | -66328 | -53192 | 61.2 | 2.33 |
| 2026-12-08 | 2026-12-07T09:00 | 3.2 | 6 | -2727 | -55919 | 28.1 | 3.47 |
| 2026-12-09 | 2026-12-08T11:53 | 0.0 | 3 | 0 | -55919 | 11.4 | 6.85 |
| 2026-12-10 | 2026-12-09T12:12 (late, not counted) | 0.0 | 5 | 0 | -55919 | 21.3 | -1.7 |
| 2026-12-11 | 2026-12-10T15:24 (late, not counted) | 0.0 | 5 | 0 | -55919 | 24.4 | 1.48 |
| 2026-12-12 | 2026-12-11T15:59 (late, not counted) | 0.0 | 3 | 0 | -55919 | 12.7 | -2.39 |
| 2026-12-13 | 2026-12-12T15:45 (late, not counted) | 0.0 | 5 | 0 | -55919 | 17.5 | 0.37 |
| 2026-12-14 | 2026-12-13T14:20 (late, not counted) | 0.0 | open | | | | |
| 2026-12-15 | 2026-12-14T14:58 (late, not counted) | 0.0 | 6 | 0 | -55919 | 23.0 | -0.49 |
| 2026-12-16 | 2026-12-15T07:33 | 0.0 | open | | | | |
| 2026-12-17 | 2026-12-16T12:44 (late, not counted) | 0.0 | open | | | | |

Settled days: 10. Blocks traded: 37, of which profitable: 18. Share of block prices inside the 10-90% band: 60%. Distance below the highest total: 69055 EUR.
