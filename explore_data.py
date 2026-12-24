import csv
import json
from pathlib import Path

DATA_DIR = Path("data")

for name in ["restaurants.csv", "dishes.csv"]:
    with open(DATA_DIR / name, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    print(f"\n=== {name}: {len(rows)} rows ===")
    if rows:
        print("Columns:", list(rows[0].keys()))
        print("First row:", rows[0])

with open(DATA_DIR / "intents.json", encoding="utf-8-sig") as f:
    intents = json.load(f)
print("\n=== intents.json ===")
print(json.dumps(intents, indent=2, ensure_ascii=False)[:1500])

print("\n=== README.md ===")
print((DATA_DIR / "README.md").read_text(encoding="utf-8-sig")[:1500])