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

## Build and verify next

- [ ] **Protect customers across overlapping campaigns.** Keep another active campaign’s no-email control and untouched reserve protected for the registered window. Check when registering a test and again before simulated attempts. Show staff why a conflict was blocked and keep frozen assignments intact. Test the same audience and time window through the dashboard, including rollout after a restart. Also test that separate audiences and non-overlapping dates still work.
- [ ] **Queue simulated rollouts during quiet hours.** Show the next allowed time, attempt the job once when due, and recheck consent and budget. The classroom route already has this behavior.
- [ ] **Make the synthetic evidence checks easy to rerun.** Give reviewers a documented setup from an empty database with no API key or rehearsal records. Keep the export of original saved records separate.
- [ ] **Label what each scenario proves.** Identify checks backed by simulation, a fake provider, or live receipts. Add the new overlap and quiet-hours results after verification.

## Required for submission

- [ ] Complete the deferred demo with at least two opted-in classmates from other teams and capture provider and recipient proof for the two selected groups.
- [ ] Confirm actual project spend and account allowances. Confirm a contact-tier quote if the production estimate is for promotional email.
- [ ] Add team details, review classmate feedback, rehearse the demo, and export the final PDF and ZIP.

## Optional improvements

- [ ] Explain what each test’s sample size can detect, and show which decisions change under simpler targeting rules or different simulator assumptions.
- [ ] Compare AI providers on the same saved questions and report accuracy, latency and cost over a wider sample.

Both original rollouts remain on hold. The approved simulated verifier example uses disposable fixture data.
