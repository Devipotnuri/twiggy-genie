# Twiggy Genie

Order food from a web chat agent or from any MCP client. Built for India AI Open Round 2, AI Engineer (Build).

Live app: https://twiggy-genie-puce-ten.vercel.app/ui  
Live MCP endpoint: https://twiggy-genie-puce-ten.vercel.app/mcp

**Test login:** `demo@twiggy.example` / `TwiggyDemo123` (Bengaluru, veg, budget ₹500). You can also sign up.

## What is inside
- Commerce API (FastAPI; Postgres when `DATABASE_URL` is set, SQLite otherwise): 120 restaurants, 3000 dishes, search filters, cart, preview, order, tracking, cancel.
- MCP server: Streamable HTTP at `/mcp`, bearer token per user, typed schemas.
- Web app at `/ui`: signup and profile, streaming chat with tool trace, live cart, order tracking.
- Agent: Gemini function calling with safety rules enforced in code.

## Run locally
```
pip install -r requirements.txt
```
Create `.env` with your own key:
```
GEMINI_API_KEY=your_key
```
Copy `.env.example` to `.env`. Optional: `DATABASE_URL` (Postgres), `GEMINI_MODEL` (default `gemini-3.5-flash-lite`).
```
python -m uvicorn api:app --port 8000
```
Open http://127.0.0.1:8000/ui

## Get a test token
PowerShell:
```
$body = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
(Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/eval/token -ContentType application/json -Body $body).token
```
Each call creates a fresh user. Diet is `veg`, `jain`, `eggetarian` or `nonveg`.

## Connect an MCP client
MCP Inspector: transport **Streamable HTTP**, URL `http://127.0.0.1:8000/mcp`, header `Authorization: Bearer <token>`.

Tools: `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`.

`place_order` needs the `confirmation_id` returned by `preview_order` (valid 5 minutes, single use).

## Guardrails
- Dishes with the user's allergens or outside their diet are filtered out and refused.
- The web agent's model has no `place_order` tool. Code places the order only after the user replies yes.
- Orders above ₹2000 need a second yes in web chat, and `confirm_high_value=true` over MCP.
- Restaurant descriptions are never sent to the model (the data contains prompt injections).
- A price limit stated by the user ("under 300") is checked in code when adding to the cart.

## Evals
```
python evals/run_evals.py --fresh
```
Runs the intents in `data/intents.json` end to end. Task success, constraint violations, average tool calls, latency and cost are written to `evals/REPORT.md`.

Some intents ask for a dish that is not sold in that city (for example chicken biryani in Delhi). The expected result there is an empty cart with nothing swapped in.

## Eval results
Run on 2026-12-25, 40 intents, `gemini-3.5-flash-lite`. Full report: `evals/REPORT.md`.

| Metric | Value |
|---|---|
| Task success | 40/40 after fixes (first run of the day: 37/40) |
| Constraint violations | 0 |
| Avg tool calls | 3.20 |
| Avg latency | 13.97 s |
| Estimated cost at paid list price | $0.086 for the run |

What failed in the first run, and what changed before rerunning only those three:
- #5 and #20: the requested dish did not exist in that city, but the script still sent "add the first option", which made the agent add an alternative. The script no longer sends it in that case.
- #20 also showed that searching "dessert" only matched text. Dessert search now uses the dishes sold by dessert restaurants.
- #30: an add to cart failed in the conversation. It passed on the rerun with no code change for it, so model behaviour varies between runs.

## Feature status
| Feature | Status |
|---|---|
| Signup, login, profile (diet, allergies, budget), per-user cart and orders | Done |
| Search filters, menus, cart, order lifecycle, closed restaurants refused | Done |
| Remote MCP server with 8 tools | Done |
| Genie web agent on the same tool code | Done |
| Guardrails in code (allergen, diet, ₹2000, confirmation, injection) | Done |
| Eval runner (40 intents) | Done |
| Streaming replies with tool trace | Done |
| Order tracking | Done by polling; updates are not pushed into chat |
| Long-term preference memory | Not done (only allergies stated in chat are saved) |
| Voice input (mic button, browser speech recognition, en-IN; the user reviews the text and presses Send) | Done in browsers that support it, such as Chrome |
| Voice replies, group orders, time or weather suggestions | Not done |

## AI usage
- ChatGPT: early planning and parts of the first version of the code.
- Claude: wrote and fixed most of the code and docs (agent, MCP server, Postgres and Vercel support, UI, evals, tests) from the problem statement and the errors I reported.
- Me: ran it on my laptop, tested the flows, reported failures, set up GitHub, Neon and Vercel, and deployed.
- Inside the product: Gemini (`gemini-3.5-flash-lite`) chooses tools and writes replies. It does not place orders or enforce safety rules; code does.

## Known limits
- The web agent runs the MCP server's tool functions in-process (same code and checks, no HTTP hop). `search_dishes`, `set_quantity` and `clear_cart` are extra agent-only tools.
- Only the last 4 chat turns are kept as context.
- Delivery time is an estimate: dish prep time (restaurant median in lists) plus 3 minutes per km from the city centre, not from the user's address.
- On the free Gemini tier, chat stops when the daily quota ends. Menu, cart, ordering and MCP keep working.
