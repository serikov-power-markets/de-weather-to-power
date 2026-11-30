# Paper trading journal, German day-ahead auction

Simulation only: no orders are sent and no money is involved. Rule, risk limit and limits of the simulation are described in `src/wxpower/paper.py`.

| Delivery | Decided | MW | Blocks traded | P&L (EUR) | Cumulative | Price error (blocks) | Wind and solar error (GW) |
|---|---|---|---|---|---|---|---|
| 2026-11-27 | 2026-11-26T07:38 | 3.3 | 3 | 473 | 473 | 10.6 | -1.87 |
| 2026-11-29 | 2026-11-28T08:41 | 3.3 | 6 | -959 | -485 | 36.1 | -1.52 |
| 2026-11-30 | 2026-11-29T08:18 | 3.3 | open | | | | |
| 2026-12-01 | 2026-11-30T09:09 | 3.3 | open | | | | |

Settled days: 2. Blocks traded: 9, of which profitable: 5. Share of block prices inside the 10-90% band: 50%. Distance below the highest total: 959 EUR.
