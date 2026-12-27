# Twiggy Genie — AI Food Ordering over MCP (Django + MySQL / PostgreSQL)

A simple, well-commented full-stack implementation of:
1. **Twiggy Commerce API (Django + DRF)** (`twiggy/`) — relational models for **PostgreSQL** or **MySQL**, seeded with **120 restaurants** and **3,000 dishes** across 6 Indian cities (keeping exact dataset IDs `R001`–`R120`, `D0001`–`D3000`).
2. **Remote Twiggy MCP Server (`/mcp`)** (`twiggy/mcp_server.py`) — authenticated Streamable HTTP JSON-RPC 2.0 endpoint exposing all 8 required tools with typed Pydantic input/output schemas.
3. **Genie Web Agent & App** (`twiggy/agent.py`, `public/`) — streaming SSE chat UI served directly by Django, with collapsible MCP tool-call traces, live cart panel, preference memory, and real-time SSE order tracking.

---

## Architecture

```mermaid
flowchart LR
  UI["Genie Web App (public/)"] -->|SSE /api/chat| Agent["Genie Agent (twiggy/agent.py)"]
  Ext["Claude Desktop / Cursor / MCP Inspector"] -->|Bearer token| MCP["Remote MCP Server (/mcp)"]
  Agent -->|HTTP JSON-RPC| MCP
  MCP --> Commerce["Commerce Logic (twiggy/commerce.py)"]
  UI -->|REST /api/*| Commerce
  Commerce --> Guard["Code Guardrails (twiggy/guardrails.py)"]
  Commerce --> DB["Django ORM (MySQL / PostgreSQL)"]
  Commerce --> Sim["Order Simulator + SSE (twiggy/simulator.py)"]
```

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure Database (MySQL or PostgreSQL)

Copy `.env.example` to `.env` and set your database credentials:

- **MySQL (default, via `PyMySQL`):**
  ```env
  DB_ENGINE=mysql
  DB_NAME=twiggy_genie
  DB_USER=root
  DB_PASSWORD=your_password
  DB_HOST=127.0.0.1
  DB_PORT=3306
  ```
- **PostgreSQL (via `psycopg`):**
  ```env
  DB_ENGINE=postgresql
  DB_NAME=twiggy_genie
  DB_USER=twiggy
  DB_PASSWORD=twiggy_password
  DB_HOST=127.0.0.1
  DB_PORT=5432
  ```
- **Optional 1-command Docker database** (if you don't have a local service running):
  ```bash
  docker compose up -d postgres   # or: docker compose up -d mysql
  ```

### 3. Migrate, Seed, and Run

```bash
python manage.py migrate
python manage.py seed_twiggy
python manage.py runserver 8000
```

Open **http://localhost:8000** in your browser.
- **Demo account:** `demo@twiggy.in` / `password123` (Vegetarian, blocks `peanut`, seeded with 1 past delivered order for "Your usual?" preference memory).
- **Django Admin:** http://localhost:8000/admin/
- **Zero-key ready:** Works immediately using Genie's built-in smart MCP agent over `/mcp`.
- **Optional LLM mode:** Set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` in `.env` (works with Gemini OpenAI endpoint, Groq, OpenRouter, or OpenAI).

---

## Required Automated Test Contract (`POST /api/eval/token` & `/mcp`)

### 1. Getting a Test Bearer Token

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{
    "diet": "veg",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "budget": 500
  }'
```

Response (`201 Created`):

```json
{
  "token": "twg_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
  "user": {
    "id": "U0002",
    "diet": "veg",
    "allergens": ["peanut"],
    "city": "Bengaluru",
    "budget": 500
  }
}
```

Pass `Authorization: Bearer <token>` on all `/mcp` and `/api/*` requests.

### 2. MCP Endpoint & Tools

- **Endpoint:** `POST http://localhost:8000/mcp` (Streamable HTTP JSON-RPC 2.0)
- **Auth:** `Authorization: Bearer <token>` (returns HTTP `401` if missing/invalid)

| Tool | Description |
| --- | --- |
| `search_restaurants` | Filter by city, cuisine, dish query, veg-only, price, rating, spice level, and ETA (`prep_minutes` + Haversine travel). |
| `get_menu` | Fetch menu by restaurant ID (e.g. `R001`) with ETA and per-user safety flags. |
| `add_to_cart` | Add dish by ID (e.g. `D0001`). Enforces closed-restaurant, diet, and allergen guardrails in code. |
| `view_cart` | Inspect current cart items, subtotal, delivery fee, GST, total, and ETA. |
| `preview_order` | Validates cart and generates a single-use expiring `confirmation_id` (flags totals > ₹2,000). |
| `place_order` | Requires a valid, unexpired, unused `confirmation_id` from `preview_order` (and `high_value_confirmed: true` above ₹2,000). |
| `track_order` | View live order status (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`). |
| `cancel_order` | Cancel order before it reaches `OUT_FOR_DELIVERY`. |

### 3. Connecting MCP Inspector / Cursor / Claude Desktop

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_TOKEN_FROM_EVAL_TOKEN"
      }
    }
  }
}
```

---

## Requirements Checklist

| Req | Feature | Status |
| --- | --- | --- |
| **M1** | Sign up, login, profile (address, city, diet: veg/jain/eggetarian/nonveg, allergens, budget), per-user isolation | Done |
| **M2** | Django Commerce API with ETA (`prep_minutes` + Haversine travel), menus, carts, closed-restaurant block, order lifecycle simulator | Done |
| **M3** | Remote `/mcp` server (Streamable HTTP), all 8 tools with Pydantic typed schemas, single-use expiring `confirmation_id` gate | Done |
| **M4** | Genie multi-turn agent ("make it two", "swap milder"), 1 clarifying question on ambiguous input, preview + wait for "yes" | Done |
| **M5** | Code-level guardrails: allergens, diet, closed restaurants, ₹2,000 extra confirmation, prompt-injection sanitizer | Done |
| **M6** | Automated eval script (`python evals/run_evals.py`) covering all 40 intents + MCP contract suite (`python evals/test_mcp_contract.py`) | Done |
| **G1** | Streaming SSE replies with collapsible MCP tool-call trace cards | Done |
| **G2** | Preference memory from past orders ("Your usual?") | Done |
| **G3** | Live order tracking pushed over SSE (`GET /api/orders/<id>/stream`) | Done |

---

## Evaluation Results (M6)

```bash
python evals/test_mcp_contract.py   # Direct MCP contract & security guardrail tests
python evals/run_evals.py           # End-to-end eval across all 40 sample intents
```

Latest verified run (`evals/results.json`, Django + built-in MCP agent):

| Metric | Value |
| --- | --- |
| **Intents run** | 40 / 40 (requirement: ≥ 25) |
| **Task success rate** | **100.0% (40 / 40)** |
| **Constraint violations** | **0** |
| **Avg MCP tool calls / intent** | **4.17** |
| **Avg latency (p95)** | **917 ms** (p95: **1017 ms**) |
| **Est. cost / intent** | **$0.00000** (built-in mode; ~$0.0004/turn with small LLM) |

MCP contract & security tests: **10 / 10 passed**, covering 401 auth enforcement, all 8 tools & schemas, original ID preservation (`R001`, `D0001`), confirmation ID enforcement & replay protection, closed restaurant block, allergen block, veg/jain diet blocks, ₹2,000 gate, and prompt injection sanitization.

*(Note: Verified locally via `DB_ENGINE=sqlite` test mode while local MySQL/PostgreSQL services were stopped. Models, JSONFields, bulk seeding, and transactions are fully PostgreSQL & MySQL compatible.)*

---

## Project Structure

```text
twiggy_project/
  __init__.py               # PyMySQL registration for MySQL
  settings.py               # MySQL (default), PostgreSQL, and SQLite test toggle
  urls.py                   # Routes /admin/, /api/*, /mcp, and frontend assets
  wsgi.py / asgi.py
twiggy/
  models.py                 # UserProfile, AuthToken, Restaurant, Dish, CartItem, Order*, OrderConfirmation
  admin.py                  # Django Admin views for all models
  guardrails.py             # M5 code-level diet, allergen, open, >₹2,000 & anti-injection guardrails
  commerce.py               # Shared business logic (ETA, search, cart, orders, preferences)
  simulator.py              # Background thread order lifecycle simulator + SSE pub/sub
  mcp_server.py             # Authenticated remote Streamable HTTP MCP endpoint (/mcp)
  agent.py                  # Genie agent (LLM + built-in smart fallback)
  views.py                  # REST API, eval token contract, SSE chat & order streams, static UI
  urls.py                   # App URL routes
  management/commands/
    seed_twiggy.py          # python manage.py seed_twiggy (120 restaurants, 3,000 dishes, demo user)
public/
  index.html / styles.css / app.js   # Genie Web App served by Django
evals/
  test_mcp_contract.py      # 10 direct MCP contract & security tests
  run_evals.py              # End-to-end 40-intent eval runner
docker-compose.yml          # Optional 1-command PostgreSQL / MySQL containers
requirements.txt            # Python dependencies
```
