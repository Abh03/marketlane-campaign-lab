# Classroom routing check for both selected groups

26 December 2026. The test used an isolated PostgreSQL schema, a simulated mail provider and a fixed local clock. The two original experiments were unchanged and no email was sent to classmates.

| Case | Observed result |
| --- | --- |
| Repeat buyers with fewer app visits | The saved clustering model classified the fixture persona as Group 2. After the recipient confirmed opt-in and the operator approved it, the classroom service sent the matching Group 2 test copy to the simulated provider. Two concurrent clicks yielded one accepted attempt. |
| Less recent buyers who still browse | The saved model classified the second persona as Group 3. The separate approved copy was queued at 23:00 Kolkata and reached the simulated provider once at 08:00 the next day. Rerunning the worker returned an empty queue. |
| Eligibility | Both groups blocked approval before opt-in. Cross-group approvals, a duplicate inbox, an unsupported group, a synthetic seed address and an opt-out after approval were blocked. |
| Unknown provider outcome | A Group 3 timeout was recorded as `UNCERTAIN`. A repeat send was blocked and the original attempt key remained in use. The main fixture suite separately verifies signed callback reconciliation without a resend. |
| Recipient action and reporting | Two clicks on the same Group 3 catalog link recorded one visit. Marketing Questions read both fixture IDs and the two simulated provider acceptances from saved records. |

Run `python -B -X utf8 codebase/campaigns/verify_scenario_fixtures.py` against the development database with the saved baseline. The script writes test rows only to disposable fixture schemas. The required demonstration with actual verified, opted-in classmates remains deferred.
