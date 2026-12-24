import os, json, sqlite3
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
DB_PATH = Path("twiggy.db")

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE, password_hash TEXT,
            name TEXT, address TEXT, city TEXT DEFAULT 'Hyderabad',
            diet TEXT DEFAULT 'veg', allergens TEXT DEFAULT '[]',
            budget INTEGER DEFAULT 500, token TEXT UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS restaurants (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dishes (id TEXT PRIMARY KEY, restaurant_id TEXT, data TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS carts (user_id INTEGER PRIMARY KEY, restaurant_id TEXT, items TEXT DEFAULT '[]', updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS confirmations (confirmation_id TEXT PRIMARY KEY, user_id INTEGER, cart_snapshot TEXT NOT NULL, total_amount REAL NOT NULL, expires_at TIMESTAMP NOT NULL, used INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS orders (order_id TEXT PRIMARY KEY, user_id INTEGER, restaurant_id TEXT, items TEXT NOT NULL, total_amount REAL NOT NULL, status TEXT DEFAULT 'PLACED', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
    """)
    conn.commit()
    conn.close()
    print("[OK] Tables ready!")

def seed_dataset():
    data_dir = Path("data")
    restaurants = json.loads((data_dir / "restaurants.json").read_text(encoding="utf-8-sig"))
    dishes = json.loads((data_dir / "dishes.json").read_text(encoding="utf-8-sig"))
    conn = get_conn()
    cur = conn.cursor()
    for r in restaurants:
        rid = r.get("id") or r.get("restaurant_id")
        cur.execute("INSERT OR IGNORE INTO restaurants (id, data) VALUES (?, ?)", (rid, json.dumps(r)))
    for d in dishes:
        did = d.get("id") or d.get("dish_id")
        cur.execute("INSERT OR IGNORE INTO dishes (id, restaurant_id, data) VALUES (?, ?, ?)", (did, d.get("restaurant_id"), json.dumps(d)))
    conn.commit()
    conn.close()
    print(f"[OK] Seeded {len(restaurants)} restaurants, {len(dishes)} dishes!")

if __name__ == "__main__":
    init_db()
    seed_dataset()
