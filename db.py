"""Storage. The read-only catalog (restaurants, dishes) is always local SQLite.
Users, carts, confirmations, orders and chat sessions go to Postgres when DATABASE_URL is set."""
import json
import os
import sqlite3
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
ROOT = Path(__file__).resolve().parent
# Vercel only allows writing under /tmp
DB_PATH = Path("/tmp/twiggy.db") if os.getenv("VERCEL") else Path("twiggy.db")
CATALOG_TABLES = ("from restaurants", "from dishes")


def database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def _sqlite():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


class _Routed:
    """Same calls as a sqlite3 connection. Catalog queries stay local, the rest go to Postgres."""

    def __init__(self):
        self._local = None
        self._remote = None

    def execute(self, sql, params=()):
        if any(table in sql.lower() for table in CATALOG_TABLES):
            self._local = self._local or _sqlite()
            return self._local.execute(sql, params)
        if self._remote is None:
            import psycopg
            from psycopg.rows import dict_row
            # prepare_threshold=None: works behind a connection pooler such as Neon's
            self._remote = psycopg.connect(database_url(), row_factory=dict_row, prepare_threshold=None)
        return self._remote.execute(sql.replace("?", "%s"), params)

    def commit(self):
        for conn in (self._local, self._remote):
            if conn is not None:
                conn.commit()

    def close(self):
        for conn in (self._local, self._remote):
            if conn is not None:
                conn.close()


def get_conn():
    return _Routed() if database_url() else _sqlite()


CATALOG_SCHEMA = """
    CREATE TABLE IF NOT EXISTS restaurants (id TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS dishes (id TEXT PRIMARY KEY, restaurant_id TEXT, data TEXT NOT NULL);
"""

# Timestamps are stored as UTC text in both databases, so the code reads them the same way.
NOW_SQLITE = "CURRENT_TIMESTAMP"
NOW_POSTGRES = "(to_char(now() AT TIME ZONE 'utc', 'YYYY-MM-DD HH24:MI:SS.US'))"

USER_SCHEMA = """
    CREATE TABLE IF NOT EXISTS users (
        id {serial}, email TEXT UNIQUE, password_hash TEXT,
        name TEXT, address TEXT, city TEXT DEFAULT 'Hyderabad',
        diet TEXT DEFAULT 'veg', allergens TEXT DEFAULT '[]',
        budget INTEGER DEFAULT 500, token TEXT UNIQUE,
        created_at TEXT DEFAULT {now});
    CREATE TABLE IF NOT EXISTS carts (user_id INTEGER PRIMARY KEY, restaurant_id TEXT, items TEXT DEFAULT '[]', updated_at TEXT DEFAULT {now});
    CREATE TABLE IF NOT EXISTS confirmations (confirmation_id TEXT PRIMARY KEY, user_id INTEGER, cart_snapshot TEXT NOT NULL, total_amount REAL NOT NULL, expires_at TEXT NOT NULL, used INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS orders (order_id TEXT PRIMARY KEY, user_id INTEGER, restaurant_id TEXT, items TEXT NOT NULL, total_amount REAL NOT NULL, status TEXT DEFAULT 'PLACED', created_at TEXT DEFAULT {now});
    CREATE TABLE IF NOT EXISTS sessions (key TEXT PRIMARY KEY, data TEXT NOT NULL);
"""


def init_db():
    local = _sqlite()
    local.executescript(CATALOG_SCHEMA)
    if database_url():
        conn = get_conn()
        for statement in USER_SCHEMA.format(serial="SERIAL PRIMARY KEY", now=NOW_POSTGRES).split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.commit()
        conn.close()
    else:
        local.executescript(USER_SCHEMA.format(serial="INTEGER PRIMARY KEY AUTOINCREMENT", now=NOW_SQLITE))
    local.commit()
    local.close()
    print("[OK] Tables ready!")


def seed_dataset():
    data_dir = ROOT / "data"
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8-sig"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8-sig"))
    conn = _sqlite()
    for r in restaurants:
        rid = r.get("id") or r.get("restaurant_id")
        conn.execute("INSERT OR IGNORE INTO restaurants (id, data) VALUES (?, ?)", (rid, json.dumps(r)))
    for d in dishes:
        did = d.get("id") or d.get("dish_id")
        conn.execute("INSERT OR IGNORE INTO dishes (id, restaurant_id, data) VALUES (?, ?, ?)",
                     (did, d.get("restaurant_id"), json.dumps(d)))
    conn.commit()
    conn.close()
    print(f"[OK] Seeded {len(restaurants)} restaurants, {len(dishes)} dishes!")


if __name__ == "__main__":
    init_db()
    seed_dataset()
