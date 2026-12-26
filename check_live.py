"""Smoke test of the deployed app over MCP (no Gemini calls, so no AI quota is used).
Run: python check_live.py            (or: python check_live.py http://127.0.0.1:8000)"""
import json
import sys
from urllib import request

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://twiggy-genie-puce-ten.vercel.app"


def post(path, body, token=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = request.Request(BASE + path, data=json.dumps(body).encode(), headers=headers, method="POST")
    with request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def call(token, tool, **args):
    result = post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}, token)["result"]
    if result.get("isError"):
        raise SystemExit(f"FAIL {tool}: {result['content'][0]['text']}")
    print("OK  ", tool)
    data = result["structuredContent"]
    return data["result"] if set(data) == {"result"} else data


token = post("/api/eval/token", {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})["token"]
shop = call(token, "search_restaurants")[0]
dish = call(token, "get_menu", restaurant_id=shop["restaurant_id"])["dishes"][0]
assert "peanut" not in dish["allergens"], "allergen shown"
call(token, "add_to_cart", restaurant_id=shop["restaurant_id"], dish_id=dish["dish_id"], quantity=1)
call(token, "view_cart")
preview = call(token, "preview_order")
order = call(token, "place_order", confirmation_id=preview["confirmation_id"])
call(token, "track_order", order_id=order["order_id"])
cancelled = call(token, "cancel_order", order_id=order["order_id"])
print(f"\nALL 8 TOOLS PASSED. {dish['name']} from {shop['name']}, order {order['order_id']} {cancelled['status']}")
