# What the experiment sizes could tell us

The planner estimates the chance of detecting a five-percentage-point uplift if that effect exists under the stated baseline and statistical cutoff. This is called statistical power. These planning estimates do not change either frozen experiment.

| Saved audience | Assigned per arm | Approximate power | Per arm for 80% power | Selected by a 90-day inactivity rule |
| --- | ---: | ---: | ---: | ---: |
| Group 2, repeat buyers with few app visits | 250 | 29.0% | 831 | 182 of 833 screened customers |
| Group 3, less-recent buyers who still browse | 354 | 67.7% | 461 | 612 of 1,180 screened customers |

The simple rule would leave out 651 of the screened Group 2 customers and 568 of Group 3. It reaches a different audience from the model, which also uses order and engagement history. This comparison measures audience selection. It gives no estimate of which audience would respond better.

The simulator also varied the base email purchase effect and the random draw, while keeping the same assignments. Each cell counts how many of five seeds qualified at least one variant for human review.

| Assumed base email purchase lift | Group 2 | Group 3 |
| --- | ---: | ---: |
| 1% | 1 of 5 | 0 of 5 |
| 2.5% | 3 of 5 | 1 of 5 |
| 5% | 4 of 5 | 3 of 5 |

These are hypothetical previews under the calibrated simulation policy. Both original saved runs still say **HOLD**. Use the two comparisons within each campaign as the registered statistical family. Comparisons across campaigns here are descriptive.

The [clean evidence suite](../codebase/campaigns/README.md#rerun-the-synthetic-evidence-suite) runs this calculation through `verify_historical_simulator.py` using seeds 103 through 107.
