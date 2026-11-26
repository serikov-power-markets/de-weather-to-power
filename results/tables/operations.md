# Replay of the daily job against the research code

Runs: {"ok": 92}. Errors in MW. The job trains each month on data up to the day before the month starts minus the publication lag and corrects the level from its own stored forecasts, so the first half of July runs without correction; the research code corrects from its first month on.

| period                   | tech     |   hours |   daily job MAE |   research MAE |   TSO MAE |   daily job without correction |   research without correction |   mean abs difference job-research |   correlation job-research |
|:-------------------------|:---------|--------:|----------------:|---------------:|----------:|-------------------------------:|------------------------------:|-----------------------------------:|---------------------------:|
| 2026-07-01 to 2026-09-30 | onshore  |    2206 |        1317.81  |       1350.21  |  1188.57  |                       1326.3   |                      1345.12  |                            371.985 |                      0.998 |
| 2026-07-01 to 2026-09-30 | offshore |    2206 |         669.572 |        655.053 |   600.684 |                        824.056 |                       845.43  |                            170.895 |                      0.99  |
| 2026-07-01 to 2026-09-30 | solar    |    2206 |         956.018 |        949.406 |   779.634 |                        942.013 |                       965.792 |                            267.973 |                      1     |
| 2026-08-01 to 2026-09-30 | onshore  |    1462 |        1339.87  |       1377.9   |  1162.69  |                       1338.55  |                      1372.59  |                            363.635 |                      0.998 |
| 2026-08-01 to 2026-09-30 | offshore |    1462 |         641.363 |        654.066 |   608.413 |                        900.026 |                       933.284 |                            124.441 |                      0.996 |
| 2026-08-01 to 2026-09-30 | solar    |    1462 |         896.463 |        920.04  |   730.345 |                        853.168 |                       901.764 |                            215.053 |                      1     |
