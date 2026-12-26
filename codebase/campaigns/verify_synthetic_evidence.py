"""Rerun the synthetic evidence checks with disposable local databases and no provider keys."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from draft_store import database_url
from inspect_beauty_audience import SOURCE
from verify_clean_start import dashboard_process, fresh_database
from verify_hosted_postgres import local_port
from verify_scenario_fixtures import fixture_database


HERE = Path(__file__).resolve().parent


def run(env, script, *args):
    subprocess.run([sys.executable, "-B", "-u", "-X", "utf8", str(HERE / script), *args],
                   env=env, check=True)


def python(env, source):
    return subprocess.check_output([sys.executable, "-B", "-X", "utf8", "-c", source],
                                   cwd=HERE, env=env, text=True).strip()


def snapshot_hash():
    with SOURCE.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def main():
    before = snapshot_hash()
    env = {key: value for key, value in os.environ.items() if not key.upper().endswith("_API_KEY")}
    env.pop("MARKETLANE_SYNTHETIC_SCHEMA", None)
    env.pop("MARKETLANE_RECIPIENT_URL", None)
    env["MARKETLANE_AI_PROVIDER"] = "openai"
    env["MARKETLANE_DATABASE_URL"] = database_url()
    run(env, "verify_clean_start.py")
    with fresh_database(env["MARKETLANE_DATABASE_URL"]) as url, TemporaryDirectory(prefix="marketlane-evidence-") as root:
        workspace = Path(root)
        local = {**env, "MARKETLANE_DATABASE_URL": url, "MARKETLANE_SEGMENT_OUTPUT_DIR": str(workspace / "groups")}
        python(local, """
from classroom_delivery import initialize_classroom, rehearsal_url
from dashboard import prepare_groups
from draft_store import database_url
prepare_groups()
url = database_url()
initialize_classroom(url)
initialize_classroom(rehearsal_url(url, link_rehearsal=True))
""")
        for script in ("register_experiment.py", "simulate_experiment.py", "evaluate_experiment.py"):
            run(local, script)
        run(local, "verify_multiple_experiments.py", "--save-example")
        run(local, "verify_dashboard_rollout.py", "--save-demo")
        for script in ("verify_campaign_builder.py", "verify_scenario_fixtures.py", "verify_evaluation_gates.py",
                       "verify_rollout.py", "verify_historical_simulator.py", "verify_campaign_questions.py"):
            run(local, script)
        run(local, "verify_typed_questions.py", "--extensions-only", "--fixture")
        with dashboard_process(local_port(), local, workspace / "dashboard.log") as (origin, _):
            run(local, "verify_marketing_questions.py", "--port", str(urlsplit(origin).port))
        # The matched discount is an independent counterfactual for the same Group 3 audience.
        with fixture_database(url) as discount_url:
            discount = {**local, "MARKETLANE_DATABASE_URL": discount_url}
            plan_hash = python(discount, """
from draft_store import database_url
from register_experiment import digest
from verify_discount_experiment import register
print(digest(register(database_url())))
""")
            run(discount, "verify_discount_experiment.py", "--run", plan_hash)
        python(local, """
from draft_store import connect, database_url
from verify_dashboard_rollout import held_state
held_state(database_url())
with connect(database_url()) as db:
    for table in ('ml_model_attempts', 'ml_classroom_recipients', 'ml_classroom_deliveries'):
        assert db.execute('SELECT count(*) AS n FROM ' + table).fetchone()['n'] == 0
""")
    assert snapshot_hash() == before
    print("Synthetic evidence suite passed. The input database and student-pack snapshot were preserved.")


if __name__ == "__main__":
    main()
