# Implemented architecture

**Editable draft** · Deployment target is a local dashboard with optional hosted synthetic data.

```mermaid
flowchart LR
  S[Read-only student-pack SQLite] --> F[Cutoff-safe SQL profiles]
  F --> K[Versioned K-means groups]
  K --> A[Audience and campaign workspace]
  S --> A
  A --> E[Frozen test and assignment]
  E --> M[Simulated outcomes]
  M --> V[Mature evaluation]
  V -->|Qualifies and approver confirms| R[Simulated reserve queue]
  P[(PostgreSQL)] <--> A
  P <--> E
  P <--> M
  P <--> R
  P --> Q[Read-only question tools]
  Q <--> L[Optional Codex or Groq]
  D[Separate live classroom records] --> C[Recipient-only HTTPS service]
```

## Sources and feature grain

The bundled SQLite snapshot stays read-only. `customer_profile.sql` aggregates orders and distinct sessions before joining at one row per customer. Features use a cutoff of 1 January 2026, Asia/Kolkata. Order states written later remain unknown in the profile. K-means uses log-scaled and standardized recency, delivered orders and 90-day sessions, with seed 73. Run `seg-a1da19949c073477` records the input hash, scaler, centers and dependency versions. Startup generates the profiles and assignments if the configured output directory is missing. A rebuild checks existing artifacts without replacing a frozen experiment's input.

## Data and control flow

FastAPI and Jinja serve the local operator dashboard. `ml_campaign_versions` and `ml_campaign_actions` record drafts, reviews and scheduling. `ml_experiments` holds the registered plan, `ml_experiment_assignments` holds fixed memberships and `ml_campaign_experiments` ties a campaign revision to a test. Sorted customer IDs are shuffled with the recorded seed. A and B each compare with an untouched no-email control. Reserve members do not contribute to the test result.

`ml_simulation_runs`, `ml_simulation_customers` and `ml_simulation_events` keep source and result hashes, customer inputs and timestamped outcomes. The simulator models organic purchases in all test arms, email-specific effects, no response, fatigue, bounces, opens, clicks, opt-outs and refunds. Seeded draws depend on customer, experiment and event purpose. Identical treatments are invariant to the A/B label. New registrations can freeze historical measured rates and a separately labelled assumed email purchase effect. Existing runs replay with their registered policies.

`ml_experiment_evaluations` holds the maturity gate, unique retained buyer counts, lift, Newcombe intervals, Fisher p-values, contribution and opt-out checks. All assigned test customers remain in denominators. Both original experiments use a 0.025 per-comparison cutoff. A numerical lead must also pass practical lift, contribution and opt-out rules before an approver can review rollout.

## Rollout and audit

`ml_rollout_approvals`, `ml_rollout_jobs` and `ml_rollout_receipts` store the frozen approval, work queue and simulated attempts. PostgreSQL transaction-scoped advisory locks coordinate writes. Stable request keys and uniqueness constraints enforce replay and idempotency. Each durable reservation is rechecked before dispatch for exact channel consent, open cases, suppression, prior exposure, frequency, quiet hours, stock, offer and budget. Interrupted work can resume from saved states. No commercial message is issued by the simulation queue.

Distinct live classroom records hold explicit consent, immutable approvals, provider status and recipient actions. Live emails require an allowed verified destination and separate approvals. Synthetic addresses are blocked at the provider boundary. Signed provider callbacks validate authenticity, deduplicate events and reconcile uncertain attempts when that provider supports callbacks. Personal Gmail acceptance and catalog button clicks are separate observations. No receipt is inferred from an open or from provider acceptance alone.

The classmate dashboard offers two test personas. The frozen clustering model assigns them to the repeat-buyer or less-recent-buyer group. The server selects that group's classroom fixture from the stored persona for approval and delivery. It verifies the same group and consent at dispatch. Each fixture has its own approved copy and per-recipient request key. Personas without a known delivered order are outside these two fixtures. The personal rehearsal keeps its original repeat-buyer route and records.

## Authorization and model boundary

Staff passwords are salted and hashed. Expiring server-side sessions and role checks protect writes. Same-origin form checks protect staff submissions. `ml_staff_audit` records permission denials. Cross-campaign model prompts use masked questions and validated lookup descriptions. The model can suggest structured lookups, and MarketLane executes parameterized read-only queries with the chosen campaign and run IDs. The second model call can organize verified claims. It cannot invoke arbitrary SQL, approve or send. The guided route works with zero model calls.

## Local and hosted environments

The browser opens FastAPI locally on port 8765 for normal work. The optional Supabase demonstration runs on port 8770 and uses TLS certificate verification and the private `marketlane_synthetic_demo` schema. PostgreSQL API roles lack access to that schema. The app reads the connection string server-side. The classroom rehearsal used a separate temporary HTTPS tunnel for the recipient service on port 8766.

The public peer-review dashboard runs on Render with a dedicated synthetic workspace in Supabase. The web service accepts its exact hostname, requires staff accounts for changes, and keeps classroom writes and model calls disabled. Its database role is restricted to the practice schema. The service is independent of the laptop. Render's Free instance wakes on demand after an idle period.

`ml_model_attempts` records provider status, tokens where available, elapsed time and optional estimated cost. Docker, a long-running worker and a publicly deployed dashboard are outside the current architecture. Local clean start reduces deployment effort. The trade-off is that local UI and recipient-link uptime depend on the laptop during a demo.

See [run instructions](codebase/README.md), [trace and cost evidence](evidence/README.md), and [official scope](market-lane-campaign/MarketLane_Campaign_Student_Pack/PROJECT_BRIEF.md).
