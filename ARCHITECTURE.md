# Architecture

```
Browser (/ui) ── REST ───────────────┐
      └── /api/chat/stream ── agent.py ── Gemini
                                     │
                                     ▼
Any MCP client ── /mcp ── mcp_server.py ──► api.py (business rules) ──► db.py
```

| File | Role |
|---|---|
| `api.py` | Auth, profile, restaurants, menu, cart, preview, orders, chat endpoints |
| `agent.py` | Model loop, tools, session memory, guardrails, streaming |
| `mcp_server.py` | 8 MCP tools with typed outputs and bearer check |
| `static/index.html` | Web app |
| `evals/run_evals.py` | End-to-end eval runner |

## Why the confirmation id lives in code
A model can be talked into anything, including by text inside restaurant data. An order therefore needs an id that the server issued for one user and one cart, expires in 5 minutes and works once. A changed cart is rejected. In web chat the model cannot place orders at all.

## How the agent decides to ask or act
It asks one short question only when the request is too vague to search. Otherwise it searches and shows options. It never places an order by itself.

## Safety in layers
1. Search results contain only dishes safe for the user.
2. Cart add and preview check again.
3. Ordering needs the confirmation id.

## Streaming
`/api/chat/stream` sends one JSON object per line: `text`, `tool_start`, `tool_end`, `done`. `/api/chat` returns the same result in one response and is kept for scripts.

## Data model
| Table | Holds | Stored in |
|---|---|---|
| `restaurants`, `dishes` | the provided dataset, read only | local SQLite, seeded at startup |
| `users` | login, password hash (PBKDF2), diet, allergens, budget, token | Postgres |
| `carts` | one cart per user | Postgres |
| `confirmations` | single-use id, cart snapshot, expiry | Postgres |
| `orders` | items, total, status | Postgres |
| `sessions` | chat history and pending confirmation, keyed by a hash of the token | Postgres |

Without `DATABASE_URL` every table is in local SQLite.

## Trade-offs
- The catalog stays local so a search does not cross the network 3000 rows at a time.
- User data is in Postgres because serverless hosting has no lasting disk.
- The web agent calls the backend directly to save latency. It shares the same business rules as MCP.
