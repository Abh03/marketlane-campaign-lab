# Evidence index

This is an editable draft. The 26 December 2026 export checks the saved experiments and classroom aggregates before and after reading them. No provider messages were sent during this export.

| File | What it supports |
| --- | --- |
| [Cluster profiles](cluster_profiles.csv) | 5,200 customers, segment names, medians and group run ID |
| [Source audit queries](source_checks.sql) | Cutoff, join grain, duplicate sessions and eligibility spot checks |
| [Scenario results](scenario_results.csv) | All 24 local checks, with an evidence scope column and separate limits for controlled providers and deferred live proof |
| [Experiment plan](experiment_plan.md) and [frozen records](frozen_plans.json) | Design, windows, rules, arm sizes, stored hashes and approved copy |
| [Experiment results](experiment_results.csv) | Separate simulated experiment rows, retained purchases, margin, confidence interval, failed checks and hold decisions |
| [Matched reminder and discount experiment](discount_experiment.md) | Separate preregistered profit and safety comparison, saved results, and exact replay steps |
| [Traces](trace.jsonl) | 24 fresh guided queries, archived real provider question traces, explicitly labelled model fixtures and bounded provider usage metadata |
| [Model usage](model_usage.csv) | Per-call ledger and separately labelled question-level observations. Question traces may overlap the ledger, so use the ledger rows for totals. A blank field means the source did not report it. |
| [Benchmark measurements](benchmark_measurements.json), [verified cost inputs](cost_verification.json) and [cost projections](cost_notes.md) | Measured replay and query latency, checked public rates and separately labelled monthly estimates |
| [Cost ledger](tool_cost_ledger.csv) | Usage and provisional pricing by capability. Actual cash-spend fields await account receipts. |
| [Live integration receipts](live_integration_receipts/README.md) | Redacted hosted readback and personal rehearsal. Classmate evidence remains pending. |
| [Classroom routing checks](classroom_routing_checks.md) | Both selected groups, exercised in isolation with a simulated provider |
| [Combined rollout check](combined_rollout_check.md) | Opt-out after reservation, budget reuse after restart and duplicate prevention in one simulated scenario |
| [Campaign safety checks](campaign_safety_checks.md) | Overlap protection and simulated quiet-hours recovery |
| [Experiment planning checks](experiment_planning.md) | Power estimates, a simple targeting rule and decisions across five seeds |
| [Demo script](demo.md) | Editable eight-minute demonstration draft and deferred live placeholder |
| [Synthetic evidence suite](../codebase/campaigns/README.md#rerun-the-synthetic-evidence-suite) | Rebuilds the synthetic evidence from an empty local PostgreSQL database, including the standalone dashboard and restart check |

To repeat the saved-record evidence export, run `python -B -X utf8 codebase/export_submission_evidence.py --source-root PATH_TO_WORKING_COPY --check-hosted` from the draft checkout. The working copy needs its running local dashboard and original saved databases. Omit `--check-hosted` if the verified Supabase project is unavailable. The export reads existing records, reruns the simulator in memory and measures guided read-only questions. It does not connect to an email provider.
