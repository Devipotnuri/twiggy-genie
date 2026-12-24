from pathlib import Path

DATA_DIR = Path("data")

required_files = [
    "restaurants.csv",
    "restaurants.json",
    "dishes.csv",
    "dishes.json",
    "intents.json",
    "README.md"
]

print("TWIGGY GENIE - DATASET CHECK")
print("-" * 35)

for filename in required_files:
    file_path = DATA_DIR / filename

    if file_path.exists():
        print(f"[OK] {filename}")
    else:
        print(f"[MISSING] {filename}")

print("-" * 35)
print("Dataset verification finished!")