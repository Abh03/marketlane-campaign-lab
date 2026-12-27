"""Run MarketLane's synthetic workspace against a dedicated Supabase schema."""

import argparse
import base64
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from draft_store import RUNTIME, connect, lock_writes


URL_FILE = RUNTIME / "supabase-demo-url.txt"
SCHEMA = "marketlane_synthetic_demo"
PEER_SCHEMA = "marketlane_peer_practice"
PEER_ROLE = "marketlane_peer_practice_app"
SCHEMA_ENV = "MARKETLANE_SYNTHETIC_SCHEMA"
SUPABASE_HOST = re.compile(r"(?:db\.[a-z0-9]+\.supabase\.co|[a-z0-9.-]+\.pooler\.supabase\.com)")
PUBLIC_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")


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


def peer_practice_config(certificate):
    host = (os.getenv("MARKETLANE_PUBLIC_HOST") or os.getenv("RENDER_EXTERNAL_HOSTNAME") or "").strip().lower()
    if not PUBLIC_HOST.fullmatch(host):
        raise ValueError("Set the exact public dashboard hostname.")
    if not os.getenv("MARKETLANE_SUPABASE_DATABASE_URL", "").strip():
        raise ValueError("Supply the practice database connection through the host's secret settings.")
    url = hosted_url()
    if conninfo_to_dict(url).get("user", "").split(".", 1)[0] != PEER_ROLE:
        raise ValueError("Use the dedicated peer-practice database role.")
    try:
        ca = base64.b64decode(os.environ["MARKETLANE_SUPABASE_CA_B64"], validate=True)
    except (KeyError, ValueError):
        raise ValueError("Supply the Supabase root certificate in MARKETLANE_SUPABASE_CA_B64.") from None
    if not ca.startswith(b"-----BEGIN CERTIFICATE-----"):
        raise ValueError("Use the project's PEM root certificate.")
    certificate.write_bytes(ca)
    return host, make_conninfo(url, sslrootcert=str(certificate), application_name="marketlane-peer-practice")


def check_peer_schema(url):
    with connect(url) as db:
        db.execute("SET TRANSACTION READ ONLY")
        access = db.execute("""
            SELECT current_user = %(role)s AS correct_role,
                   has_schema_privilege(current_user, to_regnamespace(%(schema)s), 'USAGE')
                   AND has_schema_privilege(current_user, to_regnamespace(%(schema)s), 'CREATE') AS ready,
                   coalesce(has_schema_privilege(current_user, to_regnamespace(%(demo)s), 'USAGE'), false) AS demo_access,
                   EXISTS (
                       SELECT FROM pg_roles WHERE rolname IN ('anon', 'authenticated')
                       AND has_schema_privilege(oid, to_regnamespace(%(schema)s), 'USAGE')
                   ) AS exposed
        """, {"role": PEER_ROLE, "schema": PEER_SCHEMA, "demo": SCHEMA}).fetchone()
    if not (access["correct_role"] and access["ready"]) or access["demo_access"] or access["exposed"]:
        raise ValueError("The hosted practice role must be restricted to the separate private practice schema.")


def run_peer_practice(parser, port):
    import uvicorn
    from dashboard import create_app

    with TemporaryDirectory(prefix="marketlane-peer-tls-") as directory:
        try:
            host, url = peer_practice_config(Path(directory) / "supabase-ca.pem")
            check_peer_schema(url)
        except psycopg.Error:
            parser.exit(1, "The practice database connection failed. Check the Supabase credentials, certificate and network.\n")
        except ValueError as error:
            parser.exit(1, f"{error}\n")
        os.environ[SCHEMA_ENV] = PEER_SCHEMA
        os.environ["MARKETLANE_MODEL_DAILY_CALL_LIMIT"] = "0"
        uvicorn.run(create_app(url, legacy=None, synthetic_only=True, practice_host=host),
                    host="0.0.0.0", port=port, proxy_headers=True, forwarded_allow_ips="*")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-check", action="store_true", help="Run against an isolated local test schema.")
    mode.add_argument("--peer-practice", action="store_true", help="Serve the isolated synthetic peer dashboard on a cloud host.")
    args = parser.parse_args()
    os.environ.pop(SCHEMA_ENV, None)
    if args.peer_practice:
        run_peer_practice(parser, args.port if args.port is not None else int(os.getenv("PORT", "10000")))
        return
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
    try:
        prepare_schema(url, schema)
    except psycopg.Error:
        parser.exit(1, "Could not prepare the demo database. Check database access, SSL and schema permissions.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")
    os.environ[SCHEMA_ENV] = schema

    import uvicorn
    from dashboard import create_app

    uvicorn.run(create_app(url, legacy=None, synthetic_only=True), host="127.0.0.1",
                port=args.port if args.port is not None else 8770)


if __name__ == "__main__":
    main()
