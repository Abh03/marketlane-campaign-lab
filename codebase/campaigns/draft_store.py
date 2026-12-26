"""PostgreSQL storage for dashboard drafts and authorization denials."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


RUNTIME = Path(__file__).resolve().parent / "runtime"
LEGACY_DB = RUNTIME / "dashboard.sqlite3"
DATABASE_URL_FILE = RUNTIME / "postgresql-url.txt"
WRITE_LOCK = 81402650


def database_url():
    configured = os.environ.get("MARKETLANE_DATABASE_URL", "").strip()
    if not configured and DATABASE_URL_FILE.is_file():
        configured = DATABASE_URL_FILE.read_text(encoding="utf-8-sig").strip()
    if not configured:
        raise RuntimeError("Set MARKETLANE_DATABASE_URL to your PostgreSQL connection string.")
    return configured


def connect(url):
    db = psycopg.connect(url, connect_timeout=5, row_factory=dict_row)
    schema = os.environ.get("MARKETLANE_SYNTHETIC_SCHEMA")
    if schema:
        try:
            db.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            db.commit()
        except Exception:
            db.close()
            raise
    return db


def lock_writes(db):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (WRITE_LOCK,))


def initialize_model_usage(db):
    db.execute(Path(__file__).with_name("model_usage_schema.sql").read_text(encoding="utf-8"))


def initialize(url, legacy=LEGACY_DB):
    with connect(url) as db:
        lock_writes(db)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ml_draft_generations (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                copy_json JSONB NOT NULL,
                metadata_json JSONB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ml_saved_drafts (
                revision INTEGER PRIMARY KEY,
                saved_at TIMESTAMPTZ NOT NULL,
                copy_json JSONB NOT NULL,
                draft_json JSONB NOT NULL,
                generation_id BIGINT REFERENCES ml_draft_generations(id)
            );
            CREATE TABLE IF NOT EXISTS ml_dashboard_migrations (
                name TEXT PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS ml_authorization_denials (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                actor_role TEXT NOT NULL CHECK (actor_role = 'VIEWER'),
                scope TEXT NOT NULL,
                action TEXT NOT NULL,
                CHECK (
                    (scope = 'experiment' AND action IN ('launch', 'override-winner'))
                    OR (scope IN ('classmates', 'rehearsal') AND action IN ('invite', 'approve', 'send', 'opt-out'))
                )
            );
        """)
        initialize_model_usage(db)
        if legacy is not None and legacy.is_file():
            import_legacy(db, legacy)


def record_authorization_denial(url, scope, action):
    with connect(url) as db:
        db.execute("""
            INSERT INTO ml_authorization_denials (actor_role, scope, action)
            VALUES ('VIEWER', %s, %s)
        """, (scope, action))


def insert_generation(db, copy, metadata):
    row = db.execute("""
        INSERT INTO ml_draft_generations (copy_json, metadata_json)
        VALUES (%s, %s) RETURNING id
    """, (Jsonb(copy), Jsonb(metadata))).fetchone()
    return row["id"]


def find_generation(db, copy, metadata):
    existing = db.execute("""
        SELECT id FROM ml_draft_generations WHERE copy_json = %s AND metadata_json = %s
        ORDER BY id LIMIT 1
    """, (Jsonb(copy), Jsonb(metadata))).fetchone()
    return existing["id"] if existing else None


def ensure_generation(db, copy, metadata):
    lock_writes(db)
    return find_generation(db, copy, metadata) or insert_generation(db, copy, metadata)


def insert_draft(db, revision, saved_at, copy, draft, generation_id):
    db.execute("""
        INSERT INTO ml_saved_drafts (revision, saved_at, copy_json, draft_json, generation_id)
        VALUES (%s, %s, %s, %s, %s)
    """, (revision, saved_at, Jsonb(copy), Jsonb(draft), generation_id))


def latest_draft(db):
    return db.execute("SELECT * FROM ml_saved_drafts ORDER BY revision DESC LIMIT 1").fetchone()


def import_legacy(db, path):
    migration = "flask-sqlite-drafts-v1"
    if db.execute("SELECT 1 FROM ml_dashboard_migrations WHERE name = %s", (migration,)).fetchone():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        drafts = source.execute("SELECT * FROM saved_drafts ORDER BY revision").fetchall()
        if drafts and latest_draft(db):
            raise RuntimeError("Legacy draft revisions and PostgreSQL drafts both exist. "
                               "Use an empty PostgreSQL database for the initial import.")
        ids = {
            row["id"]: ensure_generation(db, json.loads(row["copy_json"]), json.loads(row["metadata_json"]))
            for row in source.execute("SELECT * FROM draft_generations ORDER BY id")
        }
        for row in drafts:
            insert_draft(db, row["revision"], row["saved_at"], json.loads(row["copy_json"]),
                         json.loads(row["draft_json"]), ids.get(row["generation_id"]))
    db.execute("INSERT INTO ml_dashboard_migrations (name) VALUES (%s)", (migration,))
