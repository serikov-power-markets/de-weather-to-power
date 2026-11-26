# Fault drill, 2026-09-01 to 2026-09-30

Every delivery day of the period is run with the stated weather sources delivering nothing; the quality checks detect it and the job falls back. The models, the training data and the level correction history are the same in all scenarios.

| scenario            | run status   | tech     |   MAE (MW) |   TSO MAE (MW) |   hours |
|:--------------------|:-------------|:---------|-----------:|---------------:|--------:|
| ECMWF missing       | degraded     | offshore |        843 |            760 |     720 |
| all weather missing | fallback     | offshore |       1522 |            760 |     720 |
| healthy             | ok           | offshore |        777 |            760 |     720 |
| ECMWF missing       | degraded     | onshore  |       1750 |           1164 |     720 |
| all weather missing | fallback     | onshore  |      10292 |           1164 |     720 |
| healthy             | ok           | onshore  |       1396 |           1164 |     720 |
| ECMWF missing       | degraded     | solar    |        950 |            708 |     720 |
| all weather missing | fallback     | solar    |       2924 |            708 |     720 |
| healthy             | ok           | solar    |        867 |            708 |     720 |
