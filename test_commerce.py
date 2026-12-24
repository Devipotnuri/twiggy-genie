from datetime import datetime, timedelta
import commerce as c

NOON = datetime(2026, 1, 1, 13, 0)
veg = {"diet": "veg", "allergens": ["dairy"], "city": "Bengaluru"}

found = c.search(veg, max_price=350, now=NOON)
assert found and all(d["veg_type"] == "veg" and "dairy" not in d["allergens"]
                     and d["price"] <= 350 and "description" not in d for d in found)

soy = {"diet": "veg", "allergens": ["soy"], "city": "Hyderabad"}
print("Chinese without soy:", len(c.search(soy, keyword="chinese", now=NOON)))

assert c.add_to_cart({}, "D0002", veg, now=NOON)[0] is False          # chicken for a veg user
assert not c.is_open(c.RESTAURANTS["R013"], NOON)                     # is_open false
assert c.is_open(c.RESTAURANTS["R010"], datetime(2026, 1, 1, 1, 0))   # overnight hours

# eggetarian: egg allowed, chicken not
egg = next(d for d in c.DISHES.values() if d["veg_type"] == "egg")
meat = next(d for d in c.DISHES.values() if d["veg_type"] == "nonveg")
assert c.diet_ok(egg, "eggetarian") and not c.diet_ok(meat, "eggetarian")
assert not c.diet_ok(egg, "veg")

# confirmation id rules
cart = {}
assert c.add_to_cart(cart, found[0]["id"], veg, now=NOON)[0]
assert c.place_order(cart, "u1", veg, "made-up-id", now=NOON)["status"] == "error"
cid = c.preview_order(cart, "u1", veg, now=NOON)["confirmation_id"]
assert c.place_order(cart, "u2", veg, cid, now=NOON)["status"] == "error"    # other user
assert c.place_order(cart, "u1", veg, cid, now=NOON + timedelta(minutes=6))["status"] == "error"  # expired
cid = c.preview_order(cart, "u1", veg, now=NOON)["confirmation_id"]
c.add_to_cart(cart, found[0]["id"], veg, now=NOON)
assert c.place_order(cart, "u1", veg, cid, now=NOON)["status"] == "error"    # cart changed
cid = c.preview_order(cart, "u1", veg, now=NOON)["confirmation_id"]
assert c.place_order(cart, "u1", veg, cid, now=NOON)["status"] == "placed"
assert c.place_order(cart, "u1", veg, cid, now=NOON)["status"] == "error"    # used twice

# above Rs 2000: ask twice
big = {}
assert c.add_to_cart(big, found[-1]["id"], veg, qty=10, now=NOON)[0]
cid = c.preview_order(big, "u1", veg, now=NOON)["confirmation_id"]
assert c.place_order(big, "u1", veg, cid, now=NOON)["status"] == "needs_second_confirmation"
assert c.place_order(big, "u1", veg, cid, big_order_confirmed=True, now=NOON)["status"] == "placed"
print("STEP 7 TESTS PASSED")
