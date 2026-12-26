# Frozen experiments

Both simulations count retained buyers per assigned customer after the refund window. They compare each email with a no-email control. The reserve participates only in a later, separately approved rollout. The original plans, messages and hashes are in [frozen_plans.json](frozen_plans.json).

| Decision | Repeat buyers | Less recent buyers who still browse |
| --- | --- | --- |
| Experiment | `repeat-buyers-email-001` | `campaign-6a7ae4d5ad5a4b2994a805652a24f688-r1` |
| Saved run | `sim-7c0f55f1ba8f143f` | `sim-acf229b2e893d05f` |
| Group and hypothesis | Repeat buyers with fewer app visits may respond to restock or discovery wording. | Less recent buyers who still browse may respond to a restock reminder or browsing inspiration. |
| A / B / control / reserve | 250 / 250 / 250 / 83 | 354 / 354 / 354 / 118 |
| Offer | No catalog offer | No catalog offer |
| Measured endpoint | Unique retained buyers divided by all assigned | Same endpoint |
| Multiple comparisons | Two-sided Fisher tests, one per treatment versus control, alpha 0.025 each | Same fixed analysis |
| Reserve decision | HOLD | HOLD |

The feature cutoff is 1 January 2026, Asia/Kolkata. The lab begins on 5 January 2026. Purchases have a seven-day observation window and the registered refund assessment has a fourteen-day maturity window. See frozen values for exact timestamps, assignment seed, minimum lift, contribution and opt-out rules. A near miss stays on hold even if the observed lift is positive. Tests with changed rules or outcomes are kept separate from these official saved runs.
