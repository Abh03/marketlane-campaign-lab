# Campaign overlap and quiet-hours checks

## Protecting another campaign’s audience

The dashboard rejected a second repeat-buyer campaign with the same dates before saving any assignments. Separate audiences still registered. The registration rule treats the lab start as inclusive and refund maturity as exclusive, so adjacent windows can share an audience. The rule rejects overlapping audiences as a group to keep their no-email controls and untouched reserves intact.

A separate rollout check saved a reservation before the next campaign became active. After a restart, the worker blocked that campaign’s control and reserve customers at dispatch and released the reserved cost. An attempted simulation write was also rejected because it would contact a protected customer. The verifier checks a backdated plan against existing receipts so a past send cannot become part of a new no-email control.

The database checks use `ml_experiment_assignments.arm` and the plan's lab window. Registration, simulation writes and rollout dispatch use the same database write lock. Saved plans and completed runs remain available for replay. The matched discount comparison uses an independent disposable workspace when rerun because it models a different decision for the same audience and dates.

## Waiting for an allowed send time

A simulated rollout job requested at 23:00 in Asia/Kolkata stayed queued with a saved 08:00 due time and zero committed cost. Two workers processing it after restart recorded one simulated attempt. An opt-out blocked another queued customer at dispatch, and the budget limit blocked the next. The dashboard shows the due time and a manager resumes the simulated queue using that lab time.

Both original rollouts remained on hold for 83 and 118 reserve customers. These checks used disposable synthetic data. The classroom demonstration remains deferred.

Run the suite from a fresh local setup using [the clean evidence command](../codebase/campaigns/README.md#rerun-the-synthetic-evidence-suite). See [SC07 and SC14](scenario_results.csv) for scope and verifier references.
