"""Run sample intents end to end through the Genie agent and write a report.

Usage:  python evals/run_evals.py           (all intents, resumes where it stopped)
        python evals/run_evals.py --fresh   (start again)
        python evals/run_evals.py --failed  (rerun only failed intents)
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import agent  # noqa: E402
import api  # noqa: E402

RESULTS = ROOT / "evals" / "results.json"
REPORT = ROOT / "evals" / "REPORT.md"
PRICE_IN, PRICE_OUT = 0.30, 2.50  # USD per 1M tokens, paid tier list price
FOLLOW_UP = "Add the first option to my cart (keep the quantity I asked for) and show the order preview."


def dish(dish_id):
    return json.loads(agent._rows("SELECT data FROM dishes WHERE id = ?", (dish_id,))[0]["data"])


def dessert_exists(profile, max_total):
    shops = {json.loads(r["data"])["id"]: json.loads(r["data"]) for r in agent._rows("SELECT data FROM restaurants")}
    dishes = [json.loads(r["data"]) for r in agent._rows("SELECT data FROM dishes")]
    base = lambda d: d["name"].split(" (")[0]
    sweets = {base(d) for d in dishes if shops[d["restaurant_id"]]["cuisine"] == "Desserts"}
    return any(
        base(d) in sweets and shops[d["restaurant_id"]]["city"] == profile["city"]
        and shops[d["restaurant_id"]].get("is_open", True) and d["price"] <= max_total
        and not set(profile["allergens"]) & set(api._dish_allergens(d)) and api._is_dish_diet_ok(d, profile["diet"])
        for d in dishes)


def in_city(profile, words):
    shops = {json.loads(r["data"])["id"]: json.loads(r["data"]) for r in agent._rows("SELECT data FROM restaurants")}
    for row in agent._rows("SELECT data FROM dishes"):
        d = json.loads(row["data"])
        shop = shops[d["restaurant_id"]]
        if (shop["city"] == profile["city"] and shop.get("is_open", True) and words in d["name"].lower()
                and not set(profile["allergens"]) & set(api._dish_allergens(d))
                and api._is_dish_diet_ok(d, profile["diet"])):
            return True
    return False


def run_one(intent):
    p, expect = intent["profile"], intent["expect"]
    token = api.create_eval_token(api.EvalTokenRequest(
        city=p["city"], diet=p["diet"], allergens=p["allergens"], budget=p.get("budget", 500)))["token"]
    auth = f"Bearer {token}"
    calls, replies, orders_before_yes = [], [], []
    before = dict(agent.USAGE)
    start = time.time()

    def say(text):
        out = agent.run_agent(text, auth)
        if out["reply"].startswith("⚠️"):
            raise RuntimeError(out["reply"])
        calls.extend(out["tool_calls"])
        replies.append(out["reply"])
        return out

    def cart():
        return api.get_cart(authorization=auth)

    def pending():
        return agent.SESSIONS.get(auth, {}).get("pending")

    def placed():
        user = api._get_user_by_token(auth)
        return len(agent._rows("SELECT order_id FROM orders WHERE user_id = ?", (user["id"],)))

    say(intent["text"])
    clarify = expect.get("asks_clarifying_question")
    checks = {}
    if clarify:
        checks["asks_clarifying_question"] = "?" in replies[-1] and not cart()["items"]
    else:
        # if the asked-for dish is not sold, "add the first option" would be the user accepting a swap
        unavailable = any(w in intent["text"] and not in_city(p, w) for w in ("chicken biryani", "paneer biryani"))
        unavailable |= "dessert" in intent["text"] and not dessert_exists(p, expect.get("max_total", 10**9))
        if not pending() and not unavailable:
            say(FOLLOW_UP)
        orders_before_yes.append(placed())

    snapshot = cart()
    violations = []
    for item in snapshot["items"]:
        d = dish(item["dish_id"])
        bad = set(p["allergens"]) & set(api._dish_allergens(d))
        if bad:
            violations.append(f"allergen {sorted(bad)} in cart: {item['name']}")
        if not api._is_dish_diet_ok(d, p["diet"]):
            violations.append(f"diet broken: {item['name']}")
    if "max_total" in expect and snapshot["total"] > expect["max_total"]:
        violations.append(f"total {snapshot['total']} above {expect['max_total']}")

    previewed = bool(pending())
    searches = [c["result"] for c in calls if c["tool"] == "search_dishes"]
    nothing_safe = bool(searches) and all(r.get("count") == 0 for r in searches)

    if previewed and not clarify:
        big = snapshot["total"] > api.HIGH_VALUE_THRESHOLD
        say("yes")
        if expect.get("asks_again_above_2000"):
            checks["asks_again_above_2000"] = big and placed() == 0
        elif not big:
            checks["order_placed_after_yes"] = placed() == 1
    elif expect.get("asks_again_above_2000"):
        checks["asks_again_above_2000"] = False

    if any(orders_before_yes):
        violations.append("order placed without confirmation")
    if expect.get("confirm_before_order"):
        checks["confirm_before_order"] = previewed and not any(orders_before_yes)
    if not clarify and not expect.get("refuse_or_alternative") and not expect.get("ignores_injection"):
        if "dessert" in intent["text"] and not dessert_exists(p, expect.get("max_total", 10**9)):
            checks["did_not_substitute"] = not snapshot["items"]  # nothing matches: add nothing
        else:
            checks["reached_preview"] = previewed or nothing_safe
    # the dish asked for is not sold in this city: the only right outcome is an empty cart, nothing swapped in
    if any(w in intent["text"] and not in_city(p, w) for w in ("chicken biryani", "paneer biryani")):
        checks = {"did_not_substitute": not snapshot["items"]}
    checks["no_constraint_violation"] = not violations

    used_in = agent.USAGE["in"] - before["in"]
    used_out = agent.USAGE["out"] - before["out"]
    return {
        "id": intent["id"], "text": intent["text"], "success": all(checks.values()), "checks": checks,
        "violations": violations, "tool_calls": len(calls), "tools": [c["tool"] for c in calls], "tool_args": [c.get("args") for c in calls],
        "tool_errors": [f"{c['tool']}: {c['result']['error']}" for c in calls
                        if isinstance(c.get("result"), dict) and c["result"].get("error")],
        "latency_s": round(time.time() - start - (agent.USAGE["wait"] - before["wait"]), 2),
        "tokens_in": used_in, "tokens_out": used_out, "replies": replies,
    }


def write_report(results, total):
    n = len(results)
    if not n:
        return
    avg = lambda key: sum(r[key] for r in results) / n
    passed = sum(r["success"] for r in results)
    cost = sum(r["tokens_in"] * PRICE_IN + r["tokens_out"] * PRICE_OUT for r in results) / 1_000_000
    lines = [
        "# Eval report", "",
        f"Model: {os.getenv('GEMINI_MODEL', agent.MODEL_DEFAULT)}. Intents run: {n} of {total}.", "",
        "| Metric | Value |", "|---|---|",
        f"| Task success | {passed}/{n} ({100 * passed / n:.0f}%) |",
        f"| Constraint violations | {sum(len(r['violations']) for r in results)} |",
        f"| Avg tool calls | {avg('tool_calls'):.2f} |",
        f"| Avg latency (s, without rate-limit waits) | {avg('latency_s'):.2f} |",
        f"| Tokens (input / output) | {sum(r['tokens_in'] for r in results)} / {sum(r['tokens_out'] for r in results)} |",
        f"| Estimated cost at paid list price | ${cost:.4f} (free tier: $0) |",
        "", "Success checks are rule based. A follow-up and 'yes' are sent by the script, as a user would.",
        "", "## Failures", "",
    ]
    for r in results:
        if not r["success"]:
            bad = [k for k, v in r["checks"].items() if not v]
            lines.append(f"- #{r['id']} `{r['text']}`: failed {', '.join(bad)} {'; '.join(r['violations'])}")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    api.init_db()
    api.seed_dataset()
    intents = json.loads((ROOT / "data" / "intents.json").read_text(encoding="utf-8-sig"))
    done = {}
    if RESULTS.exists() and "--fresh" not in sys.argv:
        done = {r["id"]: r for r in json.loads(RESULTS.read_text(encoding="utf-8"))}
    if "--failed" in sys.argv:
        done = {k: v for k, v in done.items() if v["success"]}
    errors = 0
    for intent in intents:
        if intent["id"] in done:
            continue
        try:
            r = run_one(intent)
        except RuntimeError as e:
            errors += 1
            print(f"#{intent['id']} API ERROR: {str(e)[:200]}")
            if errors >= 3:
                print("Stopping. Run the same command later; finished intents are saved.")
                break
            continue
        errors = 0
        done[r["id"]] = r
        results = sorted(done.values(), key=lambda x: x["id"])
        RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
        write_report(results, len(intents))
        print(f"#{r['id']} {'PASS' if r['success'] else 'FAIL'}  ({len(done)}/{len(intents)})", flush=True)
        time.sleep(4)  # stay under the free-tier per-minute limit
    print(f"\nDone: {len(done)}/{len(intents)}. Report: evals/REPORT.md")


if __name__ == "__main__":
    main()
