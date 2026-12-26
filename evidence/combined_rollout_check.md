# Combined simulated rollout check

Verified on 26 December 2026 for SC13 and SC19. A separate test campaign used a temporary PostgreSQL schema and a copy of the student pack’s SQLite data. Its approved budget was ₹121.94, enough for one simulated email (₹0.08) and its estimated discount (₹121.86).

| Step | Verified result |
| --- | --- |
| Reserve the budget, then record an opt-out before dispatch | A fresh worker process blocked the original job with `EMAIL_CONSENT_REQUIRED`. It released the full reservation and recorded zero cost and no receipt for that job. |
| Give the released budget to an eligible replacement | Two workers processed the same request. Exactly one simulated receipt was recorded, and committed cost was ₹121.94. |
| Process the rest of the queue | All 81 remaining jobs were blocked with `APPROVED_BUDGET_EXHAUSTED`. |
| Restart and retry again | All 83 job rows and the single receipt matched exactly, including its timestamp. |

The verifier checks saved jobs and committed cost in `ml_rollout_jobs` and attempt records in `ml_rollout_receipts`. The run used no email provider. Before-and-after checks in the project workspace confirmed that the original 83- and 118-customer rollouts stayed on hold and the classroom and personal rehearsal records matched. The live classmate demo remains deferred.

Run from a workspace with the saved baseline and the student pack in place. The verifier creates and removes a temporary schema for each check.

```powershell
python -B -X utf8 codebase/campaigns/verify_rollout.py
```
