# Matched reminder and discount experiment

This independent synthetic test asks whether adding a 10% grocery discount to the same reminder increases retained profit. The two original experiments retain their own plans and results in `experiment_results.csv`.

- **Frozen plan:** `campaign-f0cc2d4874dd44cd99e27476d6962130-r1`, registered 14:17:06 UTC on 26 December 2026. The first run was stored 14:17:28 UTC. See [plan JSON](discount_plan.json) for exact inputs and hash.
- **Design:** Group 3. A, B and no-email control each received 354 assignments, with another 118 in reserve. A and B share the exact reminder. B alone receives `OF04-D10`, a 10% grocery discount with a ₹500 basket minimum, ₹200 cap and ₹5,000 subsidy budget. The simulator uses the same item in all three groups and allows eligible B organic purchases to redeem after email delivery. It assumes a 2.5-point additional email purchase effect from the discount before attention adjustment.
- **Decision rule:** B must improve profit by at least ₹10 per assigned customer over A, with a single 95% Welch interval above zero, and avoid negative contribution lift versus no email. B may trail A by at most two retained-buyer percentage points and must stay within the 2% opt-out cap. The 354-per-arm experiment is exploratory relative to the planning estimate of 1,570 per arm.
- **Result:** A had 25 retained buyers at ₹36.67 per assigned customer, B had 27 at ₹29.37, and control had 14 at ₹19.80. B's margin difference versus A was −₹7.30, with a 95% range from −₹25.43 to +₹10.82. The profit gates versus A failed. Three opt-outs in B met the cap. Redemptions used ₹3,713.36 of the ₹5,000 budget. All 118 reserve customers remain on hold. See [results JSON](discount_results.json).

Reproduce against a separate local synthetic database. This comparison models an alternative to the original Group 3 experiment for the same audience and dates. The second command requires the exact frozen plan hash emitted by the first. The [synthetic evidence suite](../codebase/campaigns/README.md#rerun-the-synthetic-evidence-suite) creates that separate workspace automatically.

```powershell
$registeredDiscount = python -B -X utf8 codebase/campaigns/verify_discount_experiment.py --register | ConvertFrom-Json
$registeredDiscount.plan
python -B -X utf8 codebase/campaigns/verify_discount_experiment.py --run $registeredDiscount.plan_sha256
```

The verifier compares the saved and recomputed evaluation, replays the event stream, checks B-only redemption and rejects an over-budget event set. It does not approve or run a rollout. The observed advantage or loss is a consequence of the registered assumptions and synthetic draw.
