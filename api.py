import hashlib
import json
from functools import lru_cache
from statistics import median
import logging
import queue
import threading
import math
import secrets
import uuid
from pathlib import Path
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.responses import FileResponse, RedirectResponse

from pydantic import BaseModel

from db import get_conn, init_db, seed_dataset

app = FastAPI(title="Twiggy Genie Commerce API", version="0.1.0")

HIGH_VALUE_THRESHOLD = 2000.0
CONFIRMATION_TTL_MINUTES = 5
ORDER_STAGES = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
]
ORDER_STAGE_SECONDS = 30


def _now() -> datetime:
    return datetime.utcnow()


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 200_000)
    return f"{salt}${digest.hex()}"


def _password_ok(password: str, stored: str) -> bool:
    salt, _, _ = (stored or "").partition("$")
    try:
        return secrets.compare_digest(_hash_password(password, salt), stored)
    except ValueError:
        return False


def _parse_json(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _simulate_order_status(order_row: Dict[str, Any], stage_seconds: int = ORDER_STAGE_SECONDS) -> str:
    current = str(order_row.get("status") or "PLACED").upper()
    if current in ("CANCELLED", "DELIVERED"):
        return current

    created_raw = order_row.get("created_at")
    if not created_raw:
        return current

    try:
        created_dt = datetime.fromisoformat(str(created_raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return current

    elapsed = max(0.0, (_now() - created_dt).total_seconds())
    stage_idx = min(len(ORDER_STAGES) - 1, int(elapsed // max(1, stage_seconds)))
    current_idx = ORDER_STAGES.index(current) if current in ORDER_STAGES else 0
    return ORDER_STAGES[max(current_idx, stage_idx)]


@lru_cache(maxsize=1)
def _prep_by_restaurant() -> Dict[str, int]:
    """Typical (median) dish prep time of each restaurant."""
    conn = get_conn()
    try:
        rows = conn.execute("SELECT data FROM dishes").fetchall()
    finally:
        conn.close()
    times: Dict[str, list] = {}
    for row in rows:
        dish = _parse_json(row["data"], {})
        times.setdefault(dish.get("restaurant_id"), []).append(int(dish.get("prep_minutes") or 20))
    return {rid: int(median(values)) for rid, values in times.items()}


def _travel_minutes(data: Dict[str, Any], city: Optional[str] = None) -> int:
    city_centers = {
        "bengaluru": (12.9716, 77.5946),
        "hyderabad": (17.3850, 78.4867),
        "mumbai": (19.0760, 72.8777),
        "delhi": (28.6139, 77.2090),
        "chennai": (13.0827, 80.2707),
        "pune": (18.5204, 73.8567),
    }
    key = (city or str(data.get("city") or "bengaluru")).strip().lower()
    base_lat, base_lng = city_centers.get(key, city_centers["bengaluru"])

    try:
        lat = float(data["lat"])
        lng = float(data["lng"])
        r = 6371.0
        p1, p2 = math.radians(base_lat), math.radians(lat)
        dp = math.radians(lat - base_lat)
        dl = math.radians(lng - base_lng)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        distance_km = 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    except Exception:
        distance_km = 4.0

    return max(5, int(round(distance_km * 3.0)))


def _estimate_eta_minutes(data: Dict[str, Any], city: Optional[str] = None) -> int:
    """ETA = prep time + distance-based travel time (3 minutes per km from the city centre)."""
    return _prep_by_restaurant().get(data.get("id"), 20) + _travel_minutes(data, city=city)


ALLERGEN_ALIASES = {
    "peanuts": ["peanut"], "groundnut": ["peanut"], "groundnuts": ["peanut"],
    "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
    "tree nut": ["tree_nut"], "tree nuts": ["tree_nut"], "tree-nut": ["tree_nut"], "tree-nuts": ["tree_nut"],
    "tree_nuts": ["tree_nut"], "milk": ["dairy"], "lactose": ["dairy"], "wheat": ["gluten"], "eggs": ["egg"],
    "soya": ["soy"], "seafood": ["shellfish"], "prawn": ["shellfish"], "prawns": ["shellfish"],
}


def _canonical_allergens(values) -> List[str]:
    """'Peanuts', 'tree nuts', 'milk' -> the names used in the dataset."""
    out = set()
    for value in values or []:
        word = str(value).strip().lower()
        out.update(ALLERGEN_ALIASES.get(word, [word]))
    return sorted(w for w in out if w)


def _get_user_by_token(authorization: Optional[str]) -> Dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM users WHERE token = ?", (token,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=401, detail="Invalid token")
    user = dict(row)
    user["allergens"] = _canonical_allergens(_parse_json(user.get("allergens"), []))
    if str(user.get("diet") or "").strip().lower() == "vegetarian":
        user["diet"] = "veg"
    return user


def _dish_id(d: Dict[str, Any]) -> str:
    return str(d.get("id") or d.get("dish_id") or "")


def _dish_price(d: Dict[str, Any]) -> float:
    for k in ("price", "price_inr", "cost", "amount"):
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except Exception:
                pass
    return 0.0


def _dish_allergens(d: Dict[str, Any]) -> List[str]:
    val = d.get("allergens") or d.get("allergen") or []
    if isinstance(val, str):
        return [x.strip().lower() for x in val.split(",") if x.strip()]
    if isinstance(val, list):
        return [str(x).strip().lower() for x in val if str(x).strip()]
    return []


def _is_dish_diet_ok(d: Dict[str, Any], diet: str) -> bool:
    diet = (diet or "").lower().strip()
    if not diet or diet in ("non-veg", "non_veg", "nonveg", "any"):
        return True

    if diet == "jain":
        if d.get("jain_friendly") is False or d.get("is_jain") is False:
            return False
        text = " ".join(
            str(d.get(k, "")).lower()
            for k in (
                "name",
                "description",
                "category",
                "diet",
                "diet_type",
                "veg_type",
                "tags",
                "ingredients",
            )
        )
        blocked_jain = ("non-veg", "non_veg", "nonveg", "egg", "onion", "garlic", "potato", "root")
        if any(word in text for word in blocked_jain):
            return False
        allergens = " ".join(_dish_allergens(d))
        if any(word in allergens for word in ("onion", "garlic", "egg")):
            return False
        return True

    tags = " ".join(
        str(d.get(k, "")).lower()
        for k in ("diet", "diet_type", "category", "veg_type", "is_veg", "tags")
    )
    if diet == "veg":
        if "non-veg" in tags or "non_veg" in tags or "nonveg" in tags or "egg" in tags:
            return False
        return ("veg" in tags) or (d.get("is_veg") is True)
    if diet in ("eggetarian", "egg"):
        if "non-veg" in tags or "non_veg" in tags or "nonveg" in tags:
            return False
        return True
    return True


class EvalTokenRequest(BaseModel):
    email: Optional[str] = None
    name: Optional[str] = "Eval User"
    city: Optional[str] = "Hyderabad"
    diet: Optional[str] = "eggetarian"
    allergens: List[str] = []
    budget: int = 1500


class SignupRequest(BaseModel):
    email: str
    password: str
    name: Optional[str] = "Twiggy User"
    address: Optional[str] = "Banjara Hills, Hyderabad"
    city: Optional[str] = "Hyderabad"
    diet: Optional[str] = "veg"
    allergens: List[str] = []
    budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    budget: Optional[int] = None


class CartAddRequest(BaseModel):
    restaurant_id: str
    dish_id: str
    quantity: int = 1


class PreviewOrderRequest(BaseModel):
    confirm_high_value: bool = False


class PlaceOrderRequest(BaseModel):
    confirmation_id: str


class ChatRequest(BaseModel):
    message: str


@app.on_event("startup")
def on_startup():
    init_db()
    seed_dataset()
    seed_demo_user()


DEMO_EMAIL, DEMO_PASSWORD = "demo@twiggy.example", "TwiggyDemo123"  # public test login, listed in the README


def seed_demo_user():
    conn = get_conn()
    try:
        if not conn.execute("SELECT id FROM users WHERE email = ?", (DEMO_EMAIL,)).fetchone():
            conn.execute(
                "INSERT INTO users (email, password_hash, name, address, city, diet, allergens, budget, token) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (email) DO NOTHING",
                (DEMO_EMAIL, _hash_password(DEMO_PASSWORD), "Demo User", "MG Road", "Bengaluru", "veg", "[]", 500,
                 f"tg_{secrets.token_urlsafe(24)}"),
            )
            conn.commit()
    finally:
        conn.close()


@app.get("/health")
def health():
    return {"status": "ok", "service": "twiggy-genie"}

@app.get("/")
def home():
    return RedirectResponse("/ui")


@app.get("/ui")
def genie_ui():
    return FileResponse(Path(__file__).resolve().parent / "static" / "index.html")



@app.post("/api/eval/token")
def create_eval_token(req: EvalTokenRequest):
    email = req.email or f"eval_{uuid.uuid4().hex[:10]}@twiggy.local"
    token = f"tg_eval_{secrets.token_urlsafe(24)}"
    allergens_json = json.dumps([a.lower().strip() for a in req.allergens])

    conn = get_conn()
    try:
        conn.execute(
            """
            INSERT INTO users (email, password_hash, name, address, city, diet, allergens, budget, token)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                email,
                _hash_password(secrets.token_hex(8)),
                req.name,
                f"{req.city} Eval Address",
                req.city,
                req.diet,
                allergens_json,
                req.budget,
                token,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT id, email, name, city, diet, allergens, budget, token FROM users WHERE token = ?", (token,)).fetchone()
    finally:
        conn.close()

    user = dict(row)
    user["allergens"] = _parse_json(user.get("allergens"), [])
    return {"token": token, "user": user}


@app.post("/api/auth/signup")
def signup(req: SignupRequest):
    token = f"tg_{secrets.token_urlsafe(24)}"
    conn = get_conn()
    try:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (req.email,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="Email already registered")
        conn.execute(
            """
            INSERT INTO users (email, password_hash, name, address, city, diet, allergens, budget, token)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.email,
                _hash_password(req.password),
                req.name,
                req.address,
                req.city,
                req.diet,
                json.dumps([a.lower().strip() for a in req.allergens]),
                req.budget,
                token,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"token": token, "email": req.email}


@app.post("/api/auth/login")
def login(req: LoginRequest):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (req.email,)
        ).fetchone()
        if not row or not _password_ok(req.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid credentials")
        token = row["token"] or f"tg_{secrets.token_urlsafe(24)}"
        conn.execute("UPDATE users SET token = ? WHERE id = ?", (token, row["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"token": token, "email": req.email}


@app.get("/api/profile")
def get_profile(authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    user.pop("password_hash", None)
    return user


@app.patch("/api/profile")
def update_profile(req: ProfileUpdateRequest, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    updates = []
    params = []
    for field in ("name", "address", "city", "diet", "budget"):
        val = getattr(req, field)
        if val is not None:
            updates.append(f"{field} = ?")
            params.append(val)
    if req.allergens is not None:
        updates.append("allergens = ?")
        params.append(json.dumps([a.lower().strip() for a in req.allergens]))
    if updates:
        params.append(user["id"])
        conn = get_conn()
        try:
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
            conn.commit()
        finally:
            conn.close()
    return get_profile(authorization)


@app.get("/api/restaurants")
def list_restaurants(
    city: Optional[str] = None,
    query: Optional[str] = None,
    cuisine: Optional[str] = None,
    open_only: bool = False,
    min_rating: Optional[float] = None,
    max_price_band: Optional[int] = None,
    max_eta: Optional[int] = None,
):
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, data FROM restaurants").fetchall()
    finally:
        conn.close()

    results = []
    for r in rows:
        data = _parse_json(r["data"], {})
        data.setdefault("id", r["id"])
        is_open = bool(data.get("is_open", True))
        if open_only and not is_open:
            continue
        if city and city.lower() not in str(data.get("city", "")).lower():
            continue
        if cuisine and cuisine.lower() not in str(data.get("cuisine", "")).lower():
            continue
        if min_rating is not None and float(data.get("rating") or 0) < min_rating:
            continue
        if max_price_band is not None and int(data.get("price_band") or 99) > max_price_band:
            continue
        eta = _estimate_eta_minutes(data, city=city)
        if max_eta is not None and eta > max_eta:
            continue
        if query:
            hay = f"{data.get('name', '')} {data.get('cuisine', '')} {data.get('description', '')}".lower()
            if query.lower() not in hay:
                continue
        data["eta_minutes"] = eta
        results.append(data)
    return {"count": len(results), "restaurants": results}


@app.get("/api/restaurants/{restaurant_id}/menu")
def get_menu(
    restaurant_id: str,
    query: Optional[str] = None,
    authorization: Optional[str] = Header(default=None),
):
    user_allergens: List[str] = []
    user_diet: Optional[str] = None
    if authorization:
        user = _get_user_by_token(authorization)
        user_allergens = [a.lower() for a in user.get("allergens", [])]
        user_diet = user.get("diet")

    conn = get_conn()
    try:
        r_row = conn.execute("SELECT id, data FROM restaurants WHERE id = ?", (restaurant_id,)).fetchone()
        if not r_row:
            raise HTTPException(status_code=404, detail="Restaurant not found")
        d_rows = conn.execute("SELECT id, data FROM dishes WHERE restaurant_id = ?", (restaurant_id,)).fetchall()
    finally:
        conn.close()

    restaurant = _parse_json(r_row["data"], {})
    restaurant.setdefault("id", r_row["id"])

    dishes = []
    for row in d_rows:
        d = _parse_json(row["data"], {})
        d.setdefault("id", row["id"])
        if query:
            hay = f"{d.get('name', '')} {d.get('description', '')} {d.get('category', '')}".lower()
            if query.lower() not in hay:
                continue
        d_allergens = _dish_allergens(d)
        allergen_hits = [a for a in user_allergens if a in d_allergens]
        d["allergen_warning"] = allergen_hits
        d["diet_compatible"] = _is_dish_diet_ok(d, user_diet or "")
        dishes.append(d)

    return {"restaurant": restaurant, "count": len(dishes), "dishes": dishes}


@app.get("/api/cart")
def get_cart(authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
    finally:
        conn.close()
    if not row:
        return {"restaurant_id": None, "items": [], "total": 0.0}
    items = _parse_json(row["items"], [])
    total = sum(float(i.get("price", 0)) * int(i.get("quantity", 1)) for i in items)
    return {"restaurant_id": row["restaurant_id"], "items": items, "total": round(total, 2)}


@app.post("/api/cart/items")
def add_to_cart(req: CartAddRequest, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    if req.quantity <= 0:
        raise HTTPException(status_code=400, detail="Quantity must be positive")

    conn = get_conn()
    try:
        r_row = conn.execute("SELECT id, data FROM restaurants WHERE id = ?", (req.restaurant_id,)).fetchone()
        if not r_row:
            raise HTTPException(status_code=404, detail="Restaurant not found")
        r_data = _parse_json(r_row["data"], {})
        if r_data.get("is_open") is False:
            raise HTTPException(status_code=409, detail="Restaurant is currently closed")

        d_row = conn.execute(
            "SELECT id, data FROM dishes WHERE id = ? AND restaurant_id = ?",
            (req.dish_id, req.restaurant_id),
        ).fetchone()
        if not d_row:
            raise HTTPException(status_code=404, detail="Dish not found in this restaurant")
        d_data = _parse_json(d_row["data"], {})

        user_allergens = [a.lower() for a in user.get("allergens", [])]
        d_allergens = _dish_allergens(d_data)
        conflicts = [a for a in user_allergens if a in d_allergens]
        if conflicts:
            raise HTTPException(
                status_code=409,
                detail=f"Allergy conflict detected: {', '.join(conflicts)}",
            )

        user_diet = str(user.get("diet") or "")
        if not _is_dish_diet_ok(d_data, user_diet):
            raise HTTPException(
                status_code=409,
                detail=f"Diet conflict detected for user diet: {user_diet}",
            )

        cart_row = conn.execute("SELECT * FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
        if cart_row and cart_row["restaurant_id"] and cart_row["restaurant_id"] != req.restaurant_id:
            raise HTTPException(
                status_code=409,
                detail="Cart already has items from another restaurant. Clear cart first.",
            )

        items = _parse_json(cart_row["items"], []) if cart_row else []
        dish_key = _dish_id(d_data) or req.dish_id
        price = _dish_price(d_data)
        name = d_data.get("name") or dish_key

        merged = False
        for item in items:
            if item["dish_id"] == dish_key:
                item["quantity"] += req.quantity
                merged = True
                break
        if not merged:
            items.append({"dish_id": dish_key, "name": name, "price": price, "quantity": req.quantity})

        conn.execute(
            """
            INSERT INTO carts (user_id, restaurant_id, items, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                restaurant_id = excluded.restaurant_id,
                items = excluded.items,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user["id"], req.restaurant_id, json.dumps(items)),
        )
        conn.commit()
    finally:
        conn.close()

    return get_cart(authorization)


@app.delete("/api/cart")
def clear_cart(authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        conn.execute("DELETE FROM carts WHERE user_id = ?", (user["id"],))
        conn.commit()
    finally:
        conn.close()
    return {"status": "cleared"}


@app.post("/api/orders/preview")
def preview_order(req: PreviewOrderRequest, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        cart_row = conn.execute("SELECT * FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
        if not cart_row:
            raise HTTPException(status_code=400, detail="Cart is empty")
        items = _parse_json(cart_row["items"], [])
        if not items:
            raise HTTPException(status_code=400, detail="Cart is empty")

        r_row = conn.execute("SELECT id, data FROM restaurants WHERE id = ?", (cart_row["restaurant_id"],)).fetchone()
        r_data = _parse_json(r_row["data"], {}) if r_row else {}
        if r_data.get("is_open") is False:
            raise HTTPException(status_code=409, detail="Restaurant is currently closed")

        total = round(sum(float(i["price"]) * int(i["quantity"]) for i in items), 2)
        if total > HIGH_VALUE_THRESHOLD and not req.confirm_high_value:
            raise HTTPException(
                status_code=428,
                detail=f"High-value order (INR {total}) requires explicit confirm_high_value=true",
            )

        confirmation_id = f"cnf_{secrets.token_hex(6)}"
        expires_at = _now() + timedelta(minutes=CONFIRMATION_TTL_MINUTES)

        conn.execute(
            """
            INSERT INTO confirmations (confirmation_id, user_id, cart_snapshot, total_amount, expires_at, used)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (
                confirmation_id,
                user["id"],
                json.dumps({"restaurant_id": cart_row["restaurant_id"], "items": items}),
                total,
                expires_at.isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "confirmation_id": confirmation_id,
        "restaurant_id": cart_row["restaurant_id"],
        "items": items,
        "total_amount": total,
        "expires_at": expires_at.isoformat() + "Z",
    }


@app.post("/api/orders")
def place_order(req: PlaceOrderRequest, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        cnf = conn.execute(
            "SELECT * FROM confirmations WHERE confirmation_id = ? AND user_id = ?",
            (req.confirmation_id, user["id"]),
        ).fetchone()
        if not cnf:
            raise HTTPException(status_code=404, detail="Confirmation ID not found")
        if cnf["used"]:
            raise HTTPException(status_code=409, detail="Confirmation ID already used")
        expires_at = datetime.fromisoformat(str(cnf["expires_at"]).replace("Z", ""))
        if _now() > expires_at:
            raise HTTPException(status_code=410, detail="Confirmation ID expired (5-minute window)")

        snapshot = _parse_json(cnf["cart_snapshot"], {})
        cart = conn.execute("SELECT * FROM carts WHERE user_id = ?", (user["id"],)).fetchone()
        if not cart or _parse_json(cart["items"], []) != snapshot.get("items"):
            raise HTTPException(status_code=409, detail="Cart changed after preview. Preview again")
        order_id = f"ord_{uuid.uuid4().hex[:10]}"

        conn.execute("UPDATE confirmations SET used = 1 WHERE confirmation_id = ?", (req.confirmation_id,))
        conn.execute(
            """
            INSERT INTO orders (order_id, user_id, restaurant_id, items, total_amount, status)
            VALUES (?, ?, ?, ?, ?, 'PLACED')
            """,
            (
                order_id,
                user["id"],
                snapshot.get("restaurant_id"),
                json.dumps(snapshot.get("items", [])),
                cnf["total_amount"],
            ),
        )
        conn.execute("DELETE FROM carts WHERE user_id = ?", (user["id"],))
        conn.commit()
    finally:
        conn.close()

    return {
        "order_id": order_id,
        "restaurant_id": snapshot.get("restaurant_id"),
        "items": snapshot.get("items", []),
        "total_amount": cnf["total_amount"],
        "status": "PLACED",
    }


@app.get("/api/orders/{order_id}")
def track_order(order_id: str, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM orders WHERE order_id = ? AND user_id = ?",
            (order_id, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Order not found")
        order = dict(row)
        next_status = _simulate_order_status(order)
        if next_status != order.get("status"):
            conn.execute(
                "UPDATE orders SET status = ? WHERE order_id = ?",
                (next_status, order_id),
            )
            conn.commit()
            order["status"] = next_status
    finally:
        conn.close()

    order["items"] = _parse_json(order.get("items"), [])
    order["lifecycle_stages"] = ORDER_STAGES
    return order


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: str, authorization: Optional[str] = Header(default=None)):
    user = _get_user_by_token(authorization)
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM orders WHERE order_id = ? AND user_id = ?",
            (order_id, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Order not found")
        if row["status"] == "CANCELLED":
            return {"order_id": order_id, "status": "CANCELLED"}
        if _simulate_order_status(dict(row)) == "DELIVERED":
            raise HTTPException(status_code=409, detail="Order is already delivered")
        conn.execute("UPDATE orders SET status = 'CANCELLED' WHERE order_id = ?", (order_id,))
        conn.commit()
    finally:
        conn.close()
    return {"order_id": order_id, "status": "CANCELLED"}


@app.post("/api/chat")
def chat(req: ChatRequest, authorization: Optional[str] = Header(default=None)):
    _get_user_by_token(authorization)
    from agent import run_agent
    return run_agent(req.message, authorization)


@app.post("/api/chat/stream")
def chat_stream(req: ChatRequest, authorization: Optional[str] = Header(default=None)):
    """Same agent as /api/chat, sent as one JSON object per line: text, tool_start, tool_end, done."""
    _get_user_by_token(authorization)
    from agent import run_agent
    events: queue.Queue = queue.Queue()

    def work():
        try:
            events.put({"type": "done", **run_agent(req.message, authorization, on_event=events.put)})
        except Exception:
            logging.exception("chat failed")
            events.put({"type": "done", "reply": "Something went wrong. Please try again.", "tool_calls": []})

    threading.Thread(target=work, daemon=True).start()

    def lines():
        while True:
            event = events.get()
            yield json.dumps(event, default=str) + "\n"
            if event["type"] == "done":
                return

    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


from mcp_server import attach  # noqa: E402  (must stay after all routes)

attach(app)
