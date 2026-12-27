# Run the MarketLane draft locally

The repository includes the read-only official practice snapshot at `market-lane-campaign/MarketLane_Campaign_Student_Pack/data/marketlane_campaigns.db`. Application state is stored in a PostgreSQL database you create. The practice data and generated profile CSVs are synthetic. Local staff accounts, database credentials and any classroom recipient details are runtime-only.

Follow the [clean setup guide](campaigns/README.md) from the repository root. Use Python 3.11 and a running PostgreSQL server. Use [requirements-dashboard.lock.txt](campaigns/requirements-dashboard.lock.txt) to repeat the tested Windows dependency set. The [dashboard requirements](campaigns/requirements-dashboard.txt) name the direct and pinned dependencies. Copy the names in [.env.example](.env.example) into the shell and supply your own database URL. The example variables are read from the process environment.

Create separate analyst, manager, approver and viewer accounts using `staff.py`. Run `dashboard.py --synthetic --port 8771` against a fresh database. This initializes empty runtime tables and can rebuild the groups from the student pack. Browse [Campaigns](http://127.0.0.1:8771/campaigns), draft messages, register a test, run the simulation and review its decision. The app supports starter copy and guided answers without any model credentials. The synthetic mode disables classroom writes.

The recorded experiment exports in `../evidence/` document the original experiments. The standalone `verify_clean_start.py` check works with an empty local PostgreSQL database and a role with `CREATEDB` permission. It creates disposable data and verifies both a hold and an approved simulated rollout after restart. The default check needs no API key or Codex sign-in. See the [clean setup guide](campaigns/README.md#repeat-the-clean-start-check) for the command.

Use the [synthetic evidence suite](campaigns/README.md#rerun-the-synthetic-evidence-suite) to rerun the broader checks from that same setup, including audience overlap and quiet hours.

## Optional integration configuration

- **Codex** is the default typed provider when the Codex CLI is available and signed in. Groq is selectable and uses a private API key. Keep keys outside Git. The dashboard reads provider and model overrides from environment variables.
- **Supabase** uses `campaigns/hosted_dashboard.py` and accepts `MARKETLANE_SUPABASE_DATABASE_URL` or an ignored runtime file. Use the project certificate with `sslmode=verify-full`. The URL and certificate path are local configuration. Supabase needs no connection to this repository.
- **Classroom email** needs an explicitly approved live rehearsal, allowlisted recipients, operator approval and a configured provider. Gmail dependencies are in `campaigns/requirements-gmail.txt`. The optional temporary tunnel reaches only the recipient server. The classmate demo is deferred for this draft.

## Host a synthetic peer-review workspace

The [Render configuration](../render.yaml) starts the existing dashboard with `hosted_dashboard.py --peer-practice`. It uses a Free web service and the separate `marketlane_peer_practice` schema on Supabase. The database role `marketlane_peer_practice_app` needs usage and create access in that schema. Keep both the original workspace and the separate Supabase rehearsal schema outside this role's access.

Set `MARKETLANE_SUPABASE_DATABASE_URL` and `MARKETLANE_SUPABASE_CA_B64` as service secrets. Use the practice role's verified TLS session-pooler connection and the project's base64-encoded PEM root certificate. Render provides the service hostname and port. For another managed host, set `MARKETLANE_PUBLIC_HOST` to its exact hostname and `PORT` to its assigned port. Terminate HTTPS at the host's trusted proxy.

The practice app blocks classroom writes and uses guided answers without model calls. Staff changes require practice credentials. Persistent drafts and receipts live in the isolated Supabase schema. The Free app may take about a minute to wake after being idle. [Render Free limits](https://render.com/docs/free#spinning-down-on-idle)

## Attribution

The IIT Madras student pack supplies the synthetic source data and scenario definitions. The pack's [provenance note](../market-lane-campaign/MarketLane_Campaign_Student_Pack/SOURCE_PROVENANCE.md) documents that source. Application code uses Python SQLite, FastAPI, Uvicorn, Jinja, psycopg, NumPy, SciPy, scikit-learn, HTTPX and Standard Webhooks. The respective upstream packages retain their original licenses. Email providers, Codex CLI and the optional tunnel are external services.
