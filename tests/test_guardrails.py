"""Run: python -m unittest discover tests"""
import json
import unittest

from fastapi.testclient import TestClient

import api
from agent import mentioned_allergens


def load(name):
    with open(f"data/{name}.json", encoding="utf-8-sig") as f:
        return json.load(f)


class Guardrails(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(api.app)
        cls.client.__enter__()
        cls.shops = {r["id"]: r for r in load("restaurants")}
        cls.dishes = load("dishes")

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def user(self, **profile):
        profile.setdefault("city", "Bengaluru")
        token = self.client.post("/api/eval/token", json=profile).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def dish(self, wanted, is_open=True):
        return next(d for d in self.dishes if wanted(d)
                    and self.shops[d["restaurant_id"]]["city"] == "Bengaluru"
                    and self.shops[d["restaurant_id"]].get("is_open", True) == is_open)

    def add(self, headers, d, quantity=1):
        body = {"restaurant_id": d["restaurant_id"], "dish_id": d["id"], "quantity": quantity}
        return self.client.post("/api/cart/items", headers=headers, json=body)

    def test_allergen_is_refused_even_when_written_differently(self):
        d = self.dish(lambda d: "peanut" in d["allergens"] and d["veg_type"] == "veg")
        for word in ("peanut", "Peanuts", "nuts"):
            self.assertEqual(self.add(self.user(diet="veg", allergens=[word]), d).status_code, 409, word)

    def test_allergy_said_in_chat_is_understood(self):
        for text in ("allergy peanuts, so show me other dishes", "allergy peanut", "I have a peanut allergy",
                     "I am allergic to milk and peanuts", "no nuts please", "peanuts vaddu", "naaku peanuts allergy"):
            self.assertIn("peanut", mentioned_allergens(text), text)
        for text in ("show peanut dishes", "I am not allergic to peanuts"):
            self.assertEqual(mentioned_allergens(text), set(), text)

    def test_diet_is_enforced(self):
        self.assertEqual(self.add(self.user(diet="veg"), self.dish(lambda d: d["veg_type"] == "nonveg")).status_code, 409)
        not_jain = self.dish(lambda d: d["veg_type"] == "veg" and not d["jain_friendly"])
        self.assertEqual(self.add(self.user(diet="jain"), not_jain).status_code, 409)

    def test_closed_restaurant_takes_no_orders(self):
        headers = self.user(diet="nonveg")
        closed = next(d for d in self.dishes if not self.shops[d["restaurant_id"]].get("is_open", True))
        self.assertEqual(self.add(headers, closed).status_code, 409)

    def test_order_needs_a_fresh_confirmation(self):
        headers, other = self.user(diet="veg"), self.user(diet="veg")
        d = self.dish(lambda d: d["veg_type"] == "veg")
        self.add(headers, d)
        bad = self.client.post("/api/orders", headers=headers, json={"confirmation_id": "made_up"})
        self.assertEqual(bad.status_code, 404)
        cid = self.client.post("/api/orders/preview", headers=headers, json={}).json()["confirmation_id"]
        stolen = self.client.post("/api/orders", headers=other, json={"confirmation_id": cid})
        self.assertEqual(stolen.status_code, 404)
        self.assertEqual(self.client.post("/api/orders", headers=headers, json={"confirmation_id": cid}).status_code, 200)
        self.assertEqual(self.client.post("/api/orders", headers=headers, json={"confirmation_id": cid}).status_code, 409)

    def test_big_order_asks_again(self):
        headers = self.user(diet="veg")
        self.add(headers, self.dish(lambda d: d["veg_type"] == "veg"), quantity=50)
        self.assertEqual(self.client.post("/api/orders/preview", headers=headers, json={}).status_code, 428)


if __name__ == "__main__":
    unittest.main()
