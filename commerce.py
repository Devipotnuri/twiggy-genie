"""Twiggy Commerce core: menu, search, cart and order rules.

All safety rules live here in plain code, so a chatbot/LLM cannot skip them.
"""
import json
import math
import secrets
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
BIG_ORDER = 2000      # rupees: ask a second time above this
SPEED_KMPH = 25       # assumed delivery speed
CONFIRM_MINUTES = 5   # a confirmation id expires after this


def _load(name):
    with open(DATA_DIR / name, encoding="utf-8-sig") as f:
        return json.load(f)


RESTAURANTS = {r["id"]: r for r in _load("restaurants.json")}
DISHES = {d["id"]: d for d in _load("dishes.json")}


def is_open(restaurant, now=None):
    if not restaurant["is_open"]:
        return False
    time = (now or datetime.now()).strftime("%H:%M")
    start, end = restaurant["open_hours"].split("-")
    if start <= end:
        return start <= time < end
    return time >= start or time < end   # e.g. 18:00-02:00


def diet_ok(dish, diet):
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "jain":
        return dish["veg_type"] == "veg" and dish["jain_friendly"] is True
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    return diet == "nonveg"   # unknown diet -> allow nothing


def safe_for(dish, profile):
    return (diet_ok(dish, profile["diet"])
            and not set(dish["allergens"]) & set(profile.get("allergens", [])))


def eta_minutes(dish, user_location=None):
    """prep time + travel time. user_location = (lat, lng)."""
    if user_location is None:
        return None   # address unknown, so ETA unknown
    r = RESTAURANTS[dish["restaurant_id"]]
    lat1, lng1, lat2, lng2 = map(math.radians, (r["lat"], r["lng"], *user_location))
    x = (lng2 - lng1) * math.cos((lat1 + lat2) / 2)
    km = 6371 * math.hypot(x, lat2 - lat1)
    return round(dish["prep_minutes"] + km / SPEED_KMPH * 60)


def public_dish(dish):
    # Restaurant "description" is never returned: some contain prompt injections.
    r = RESTAURANTS[dish["restaurant_id"]]
    return {**dish, "restaurant": r["name"], "city": r["city"], "cuisine": r["cuisine"]}


def get_menu(restaurant_id):
    return [public_dish(d) for d in DISHES.values() if d["restaurant_id"] == restaurant_id]


def search(profile, keyword="", max_price=None, max_minutes=None,
           user_location=None, now=None, limit=5):
    results = []
    for dish in DISHES.values():
        r = RESTAURANTS[dish["restaurant_id"]]
        if r["city"] != profile["city"] or not is_open(r, now) or not safe_for(dish, profile):
            continue
        if keyword and keyword.lower() not in f'{dish["name"]} {r["cuisine"]}'.lower():
            continue
        if max_price is not None and dish["price"] > max_price:
            continue
        if max_minutes is not None:
            eta = eta_minutes(dish, user_location)
            if eta is None or eta > max_minutes:
                continue
        results.append(dish)
    results.sort(key=lambda d: (-d["rating"], d["price"], d["id"]))
    return [public_dish(d) for d in results[:limit]]


def add_to_cart(cart, dish_id, profile, qty=1, now=None):
    """cart is a dict {dish_id: qty}. Returns (ok, message)."""
    dish = DISHES.get(dish_id)
    if dish is None:
        return False, "No such dish"
    if type(qty) is not int or qty < 1:
        return False, "Quantity must be 1 or more"
    r = RESTAURANTS[dish["restaurant_id"]]
    if r["city"] != profile["city"]:
        return False, "Restaurant is in another city"
    if not is_open(r, now):
        return False, "Restaurant is closed"
    if not safe_for(dish, profile):
        return False, "Dish breaks your diet or allergy rules"
    if any(DISHES[i]["restaurant_id"] != r["id"] for i in cart):
        return False, "Cart already has another restaurant"
    cart[dish_id] = cart.get(dish_id, 0) + qty
    return True, "Added"


def cart_total(cart):
    return sum(DISHES[i]["price"] * q for i, q in cart.items())


# confirmation id -> what the user was shown. Moves to the database later.
CONFIRMATIONS = {}


def check_cart(cart, profile, now):
    """Return an error message, or None if the cart can still be ordered."""
    if not cart:
        return "Cart is empty"
    for dish_id in cart:   # check again: time or profile may have changed
        dish = DISHES[dish_id]
        if not is_open(RESTAURANTS[dish["restaurant_id"]], now) or not safe_for(dish, profile):
            return f"{dish_id} can no longer be ordered"
    return None


def preview_order(cart, user_id, profile, now=None):
    now = now or datetime.now()
    error = check_cart(cart, profile, now)
    if error:
        return {"status": "error", "reason": error}
    total = cart_total(cart)
    confirmation_id = secrets.token_urlsafe(8)
    CONFIRMATIONS[confirmation_id] = {
        "user_id": user_id,
        "cart": dict(cart),
        "expires": now + timedelta(minutes=CONFIRM_MINUTES),
    }
    return {"status": "preview", "confirmation_id": confirmation_id, "total": total,
            "needs_second_confirmation": total > BIG_ORDER,
            "over_budget": "budget" in profile and total > profile["budget"]}


def place_order(cart, user_id, profile, confirmation_id, big_order_confirmed=False, now=None):
    now = now or datetime.now()
    saved = CONFIRMATIONS.get(confirmation_id)
    if saved is None or saved["user_id"] != user_id:
        return {"status": "error", "reason": "Invalid confirmation id"}
    if now >= saved["expires"]:
        del CONFIRMATIONS[confirmation_id]
        return {"status": "error", "reason": "Confirmation id expired"}
    if saved["cart"] != cart:
        return {"status": "error", "reason": "Cart changed, preview again"}
    error = check_cart(cart, profile, now)
    if error:
        return {"status": "error", "reason": error}
    total = cart_total(cart)
    if total > BIG_ORDER and not big_order_confirmed:
        return {"status": "needs_second_confirmation", "total": total}
    del CONFIRMATIONS[confirmation_id]   # one id = one order
    return {"status": "placed", "total": total}
