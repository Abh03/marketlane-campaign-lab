"""Run MarketLane's synthetic workspace against a dedicated Supabase schema."""

import argparse
import os
import re

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from draft_store import RUNTIME, connect, lock_writes


URL_FILE = RUNTIME / "supabase-demo-url.txt"
SCHEMA = "marketlane_synthetic_demo"
SCHEMA_ENV = "MARKETLANE_SYNTHETIC_SCHEMA"
SUPABASE_HOST = re.compile(r"(?:db\.[a-z0-9]+\.supabase\.co|[a-z0-9.-]+\.pooler\.supabase\.com)")


def hosted_url():
    value = os.environ.get("MARKETLANE_SUPABASE_DATABASE_URL", "").strip()
    if not value and URL_FILE.is_file():
        value = URL_FILE.read_text(encoding="utf-8-sig").strip()
    if not value:
        raise ValueError("Set MARKETLANE_SUPABASE_DATABASE_URL or save the Supabase connection string in the ignored runtime/supabase-demo-url.txt file.")
    try:
        fields = conninfo_to_dict(value)
    except psycopg.Error:
        raise ValueError("Supply the PostgreSQL connection string from the Supabase Connect panel.") from None
    if (not SUPABASE_HOST.fullmatch(fields.get("host", "")) or fields.get("port", "5432") != "5432"
            or fields.get("hostaddr") or fields.get("service")):
        raise ValueError("Use the dedicated Supabase project's direct or session pooler connection on port 5432.")
    if fields.get("sslmode") != "verify-full":
        raise ValueError("Set sslmode=verify-full and use the root certificate for the Supabase connection.")
    return make_conninfo(value, application_name="marketlane-synthetic-demo")


def prepare_schema(url, schema):
    with connect(url) as db:
        lock_writes(db)
        exists = db.execute("SELECT to_regnamespace(%s) IS NOT NULL AS exists", (schema,)).fetchone()["exists"]
        identifier = sql.Identifier(schema)
        if not exists:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
            db.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(identifier))
        else:
            owned = db.execute("""
                SELECT nspowner = (SELECT oid FROM pg_roles WHERE rolname = current_user) AS owned
                FROM pg_namespace WHERE nspname = %s
            """, (schema,)).fetchone()["owned"]
            if not owned:
                raise ValueError("Use the same owner connection that created the dedicated demo schema.")
        exposed = db.execute("""
            SELECT 1 FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
              AND has_schema_privilege(oid, %s, 'USAGE')
        """, (schema,)).fetchone()
        if exposed:
            raise ValueError("The demo schema is accessible to Supabase API roles. Use a private demo schema.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--local-check", action="store_true", help="Run against an isolated local test schema.")
    args = parser.parse_args()
    if args.local_check:
        url = os.environ.get("MARKETLANE_LOCAL_CHECK_URL", "")
        schema = os.environ.get("MARKETLANE_LOCAL_CHECK_SCHEMA", "")
        if not url or not re.fullmatch(r"ml_hosted_check_[0-9a-f]{32}", schema):
            parser.error("Use the restart verifier to create an isolated local check.")
    else:
        schema = SCHEMA
        try:
            url = hosted_url()
        except ValueError as error:
            parser.exit(1, f"{error}\n")
    os.environ.pop(SCHEMA_ENV, None)
    try:
        prepare_schema(url, schema)
    except psycopg.Error:
        parser.exit(1, "Could not prepare the demo database. Check database access, SSL and schema permissions.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    os.environ[SCHEMA_ENV] = schema

    import uvicorn
    from dashboard import create_app

    uvicorn.run(create_app(url, legacy=None, synthetic_only=True), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
