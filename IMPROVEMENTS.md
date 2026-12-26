# Improvement checklist

## Done

- [x] ~~Show the next action and the staff role responsible on each campaign.~~
- [x] ~~Build customer groups from the student pack and connect drafting, approval, simulation, and rollout in the dashboard.~~
- [x] ~~Show the saved uncertainty ranges on both original experiment results.~~
- [x] ~~Verify Supabase persistence and viewer permissions.~~
- [x] ~~Route classroom fixtures to both selected groups and check eligibility and retries with a simulated provider.~~
- [x] ~~Check public pricing, usage and forecast calculations and prepare the editable peer-review draft.~~
- [x] ~~Make the verifier work from a fresh checkout and an empty database without an API key. Check a hold and an approved simulated rollout on every run.~~
- [x] ~~Test the same reminder with and without a discount. Freeze the sample size, profit rule and safety checks before running it.~~
- [x] ~~Test opt-out, budget limits, worker restart and duplicate prevention in one simulated rollout.~~ [Verification](evidence/combined_rollout_check.md)

- [x] ~~Protect no-email controls and untouched reserves across overlapping campaigns.~~ [Verification](evidence/campaign_safety_checks.md)
- [x] ~~Queue simulated rollouts during quiet hours and recheck eligibility and budget at the due time.~~ [Verification](evidence/campaign_safety_checks.md)
- [x] ~~Let reviewers rerun the synthetic evidence from an empty database without an API key or rehearsal records.~~ [Rerun guide](codebase/campaigns/README.md#rerun-the-synthetic-evidence-suite)
- [x] ~~Label the evidence scope of all 24 scenarios.~~ [Scenario results](evidence/scenario_results.csv)
- [x] ~~Compare sample size, a simple targeting rule, and simulator decisions across several seeds.~~ [Results](evidence/experiment_planning.md)

## Required for submission

- [ ] Complete the deferred demo with at least two opted-in classmates from other teams and capture provider and recipient proof for the two selected groups.
- [ ] Confirm actual project spend and account allowances. Confirm a contact-tier quote if the production estimate is for promotional email.
- [ ] Add team details, review classmate feedback, rehearse the demo, and export the final PDF and ZIP.

## Optional improvements

- [ ] Compare AI providers on the same saved questions and report accuracy, latency and cost over a wider sample.

Both original rollouts remain on hold. The approved simulated verifier example uses disposable fixture data.
