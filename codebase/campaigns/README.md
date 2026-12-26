# Start a clean synthetic MarketLane workspace

Use Python 3.11, a running local PostgreSQL server and the official student-pack database at `market-lane-campaign/MarketLane_Campaign_Student_Pack/data/marketlane_campaigns.db`. The app reads that database for historical data. PostgreSQL stores the work done in the dashboard.

## Setup

Create an empty PostgreSQL database called `marketlane_clean`, with a database user that owns it. The example below assumes a local PostgreSQL server on port 5432. Replace the connection placeholders with the new database's details. URL-encode the password portion if it contains special characters. See [.env.example](.env.example) for the available settings.

Run these PowerShell commands from the project root.

```powershell
python -m venv codebase/campaigns/runtime/clean-venv
$marketLanePython = 'codebase/campaigns/runtime/clean-venv/Scripts/python.exe'
& $marketLanePython -m pip install -r codebase/campaigns/requirements-dashboard.txt
$env:MARKETLANE_DATABASE_URL = 'postgresql://DB_USER:URL_ENCODED_PASSWORD@127.0.0.1:5432/marketlane_clean'
$env:MARKETLANE_SEGMENT_OUTPUT_DIR = 'codebase/campaigns/runtime/clean-groups'
& $marketLanePython -B -X utf8 codebase/campaigns/staff.py clean-analyst ANALYST
& $marketLanePython -B -X utf8 codebase/campaigns/staff.py clean-manager MANAGER
& $marketLanePython -B -X utf8 codebase/campaigns/staff.py clean-approver APPROVER
& $marketLanePython -B -X utf8 codebase/campaigns/staff.py clean-viewer VIEWER
& $marketLanePython -B -X utf8 codebase/campaigns/dashboard.py --synthetic --port 8771
```

The staff commands prompt for passwords. Choose a separate group output directory that does not exist yet for the first run. On startup, the app reads the raw student pack, writes one profile per customer and fits K-means to purchase recency, delivered orders and recent app visits. Customers without a known delivered order are kept in a separate group. The source database is opened read-only. Synthetic mode disables classroom writes and skips imports of saved drafts.

## Use the dashboard

Open [Campaigns](http://127.0.0.1:8771/campaigns). The campaign list and detail page show the current stage and who can act next.

1. Sign in as the analyst, select a customer group and click **Fill starter emails**. **Draft with AI** can use the configured model to suggest copy. If it is unavailable, the app fills the starter emails. Review the copy, make any changes and save. The app checks the audience and catalog terms.
2. Sign in as the manager to request approval. Sign in as the approver to approve or return that revision. The manager can then schedule and register the test. The app suggests a split and planning inputs. Registration freezes the plan and assigns customers to A, B, a no-email control and a reserve.
3. An analyst or manager clicks **Run saved simulation**. The simulator generates repeatable outcomes and evaluates the saved run at refund maturity. Check the decision and the records behind it.
4. If an email qualifies, an approver can approve the simulated rollout for reserve customers. A manager can click **Process entire simulated queue**. The queue rechecks eligibility and budgets, saves each result and resumes safely after an interruption. If neither email qualifies, the dashboard shows the reason and keeps the reserve on hold.

## Repeat the clean-start check

From a fresh checkout, install the dashboard dependencies and set `MARKETLANE_DATABASE_URL` to a local PostgreSQL connection. An empty database or the server's `postgres` maintenance database is sufficient. Use a role with `CREATEDB` permission. The verifier creates and removes its own temporary database, rebuilds groups from the student pack and starts the dashboard twice. It creates its own staff accounts. No existing MarketLane records, API key or Codex sign-in are needed.

The verifier runs both cases every time. A small two-per-arm experiment stays on HOLD and rejects rollout approval. A separate labelled qualifying fixture is approved, saves a reservation, and resumes after the dashboard restarts. It records three simulated attempts and seven budget blocks, then confirms that a retry adds no receipts. The verifier also checks a guided answer against the saved hold and verifies that no model attempts or classroom records were created.

```powershell
& 'codebase/campaigns/runtime/clean-venv/Scripts/python.exe' -B -X utf8 codebase/campaigns/verify_clean_start.py
```

Use `--live-ai` only if you also want to exercise the configured model for draft suggestions.

## Rerun the synthetic evidence suite

Use the same local PostgreSQL setup and Python environment. The suite creates disposable databases, rebuilds customer groups and baseline results from the student pack, and runs the campaign, safety, simulator, and question checks. It starts from empty classroom tables and uses test providers for provider-dependent cases.

```powershell
python -B -X utf8 codebase/campaigns/verify_synthetic_evidence.py
```

The original Group 2 and Group 3 experiments share the lab dates but have separate audiences. The matched discount comparison uses a separate workspace in the suite because it models an alternative for the same Group 3 audience and dates. The experimental lab start comes from the student pack. A new campaign cannot reuse an overlapping audience in the same workspace during that window.

For a simulated rollout deferred by quiet hours, use the displayed Asia/Kolkata due time when processing the queue again. The saved job keeps its request key and rechecks current consent, eligibility, and budget before an attempt.
