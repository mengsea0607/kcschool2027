"""Tests need a Postgres:  TEST_DATABASE_URL=postgres://postgres@127.0.0.1:5432/postgres?sslmode=disable"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "api"))
URL = os.environ.get("TEST_DATABASE_URL", "postgres://postgres@127.0.0.1:5432/postgres?sslmode=disable")
os.environ["DATABASE_URL"] = URL
import pg8000.dbapi, _db


def reset_db():
    """Empty database, then the same first-run seeding the Vercel function does."""
    import index
    raw = _db._connect(URL)
    raw.autocommit = True
    raw.cursor().execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    raw.close()
    _db._local.conn = None
    return index.open_db()
