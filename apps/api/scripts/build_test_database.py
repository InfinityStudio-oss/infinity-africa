"""Build a disposable Postgres database the way hosted Supabase would hold
it: Supabase's roles, schemas and default privileges first
(tests/postgres/supabase_bootstrap.sql), then every migration in
supabase/migrations in order.

For the *_postgres.py tests. Refuses anything that is not a local host
and a database name containing "test", and DROPS that database first.

usage: python scripts/build_test_database.py postgresql://postgres@localhost:5432/infinity_x_test
"""

import glob
import os
import sys
from urllib.parse import urlparse

import psycopg2

API_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOTSTRAP = os.path.join(API_DIR, "tests", "postgres", "supabase_bootstrap.sql")
MIGRATIONS = os.path.join(API_DIR, "..", "..", "supabase", "migrations")


def main(url: str) -> int:
    parsed = urlparse(url)
    dbname = parsed.path.lstrip("/")
    if parsed.hostname not in ("localhost", "127.0.0.1") or "test" not in dbname:
        print("refusing: host must be localhost and the database name must contain 'test'")
        return 2

    maintenance = parsed._replace(path="/postgres").geturl()
    admin = psycopg2.connect(maintenance)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(
            "select pg_terminate_backend(pid) from pg_stat_activity where datname = %s and pid <> pg_backend_pid()",
            (dbname,),
        )
        cur.execute(f'drop database if exists "{dbname}"')
        cur.execute(f'create database "{dbname}"')
    admin.close()

    conn = psycopg2.connect(url)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(open(BOOTSTRAP, encoding="utf-8").read())
        files = sorted(glob.glob(os.path.join(MIGRATIONS, "*.sql")))
        for path in files:
            try:
                cur.execute(open(path, encoding="utf-8").read())
            except Exception as exc:  # noqa: BLE001 - report which file, then stop
                print(f"FAILED at {os.path.basename(path)}: {exc}")
                return 1
    conn.close()
    print(f"ok: bootstrap + {len(files)} migrations applied to {dbname}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
