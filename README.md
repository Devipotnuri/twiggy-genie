# Twiggy Genie

Order food from a web chat agent or from any MCP client. Built for India AI Open Round 2, AI Engineer (Build).

Live URL: added after deployment.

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

## Known limits
- The web agent runs the MCP server's tool functions in-process (same code and checks, no HTTP hop). `search_dishes`, `set_quantity` and `clear_cart` are extra agent-only tools.
- Only the last 4 chat turns are kept as context.
- Delivery time estimates use a simple formula based on distance and price band.
- On the free Gemini tier, chat stops when the daily quota ends. Menu, cart, ordering and MCP keep working.
