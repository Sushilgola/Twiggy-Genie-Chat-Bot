"""
Main FastAPI Application: Twiggy Commerce API + Remote MCP Server (/mcp) + Genie Web App.

Features:
  - Auto-creates database tables (MySQL / PostgreSQL / SQLite) and auto-seeds
    120 restaurants, 3,000 dishes, and demo user (`demo@twiggy.in` / `password123`) on startup.
  - Automatic Swagger API docs at `/docs`.
  - Authenticated Streamable HTTP MCP server mounted at `/mcp`.
  - Real-time SSE streaming for Genie chat (`/api/chat`) and live order tracking (`/api/orders/{id}/stream`).
  - Serves the `public/` frontend directly at `/`.
"""
import asyncio
import json
import queue
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, selectinload

from . import agent, commerce, context_advisor, guardrails, mcp_server, seed, simulator
from .config import CITY_COORDS, DB_ENGINE, HIGH_VALUE_THRESHOLD, LLM_API_KEY, LLM_MODEL, PUBLIC_DIR
from .database import SessionLocal, get_db, init_db
from .models import Dish, Order, Restaurant, User
from .security import extract_bearer_token, verify_password


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Creates tables and seeds the dataset automatically on first startup."""
    init_db()
    db = SessionLocal()
    try:
        counts = seed.seed_database(db, force=False)
        print(f"\n🍛 Twiggy Genie (FastAPI + {DB_ENGINE}) ready!")
        print(f"📦 Database: {counts['restaurants']} restaurants, {counts['dishes']} dishes, {counts['users']} users")
        print("🔌 Remote MCP endpoint: http://localhost:8000/mcp")
        print("📖 Swagger API docs:    http://localhost:8000/docs")
        print("🤖 Demo login:          demo@twiggy.in / password123\n")
    finally:
        db.close()
    yield


app = FastAPI(
    title="Twiggy Genie API",
    description="Twiggy Commerce API, Remote MCP Server (/mcp), and Genie AI Ordering Agent",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount remote Streamable HTTP MCP endpoint at `/mcp`
app.include_router(mcp_server.router)


# ---------------------------------------------------------------------------
# Pydantic Request Models
# ---------------------------------------------------------------------------

class SignupRequest(BaseModel):
    name: str | None = None
    email: str
    password: str
    city: str = "Bengaluru"
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    diet: str = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    budget: int = 500


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    city: str | None = None
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = None


class EvalTokenRequest(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: int = 500
    address: str | None = None
    lat: float | None = None
    lng: float | None = None


class AddCartRequest(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


class UpdateCartRequest(BaseModel):
    quantity: int


class PlaceOrderRequest(BaseModel):
    confirmation_id: str = ""
    high_value_confirmed: bool = False


class ChatRequest(BaseModel):
    message: str
    stream: bool | None = None


class CreateRecipeRequest(BaseModel):
    """Payload for creating a new custom recipe and optionally adding it to the cart."""

    restaurant_id: str
    name: str
    price: int = Field(..., ge=1, le=50000)
    veg_type: str = "veg"
    jain_friendly: bool = False
    spice_level: int = Field(default=2, ge=1, le=5)
    prep_minutes: int = Field(default=20, ge=5, le=180)
    allergens: list[str] = Field(default_factory=list)
    quantity: int = Field(default=1, ge=1, le=50)
    add_to_cart: bool = True


class CreateGroupOrderRequest(BaseModel):
    restaurant_id: str | None = None
    title: str = "Group Feast"


class AddGroupItemRequest(BaseModel):
    member_name: str
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)


class PlaceGroupOrderRequest(BaseModel):
    high_value_confirmed: bool = False


# ---------------------------------------------------------------------------
# Auth Dependency Helper
# ---------------------------------------------------------------------------

def get_current_user(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> tuple[User, str]:
    """Authenticates a request via `Authorization: Bearer <token>` or `?token=` query param."""
    raw_token = extract_bearer_token(authorization) or token
    user = commerce.get_user_by_token(db, raw_token)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Log in via /api/auth/login or get a test token via POST /api/eval/token.",
        )
    return user, raw_token


# ---------------------------------------------------------------------------
# Health & Meta
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    """Returns server status, catalog counts, active database engine, and Genie mode."""
    mode = f"llm ({LLM_MODEL})" if (LLM_API_KEY and LLM_MODEL) else "builtin-mcp-agent"
    return {
        "ok": True,
        "service": "Twiggy Genie (FastAPI + MCP)",
        "database": DB_ENGINE,
        "restaurants": db.query(Restaurant).count(),
        "dishes": db.query(Dish).count(),
        "cities": list(CITY_COORDS.keys()),
        "high_value_threshold": HIGH_VALUE_THRESHOLD,
        "agent_mode": mode,
        "mcp_endpoint": "/mcp",
    }


# ---------------------------------------------------------------------------
# M1: Auth, User Profile & Required Eval Token Contract
# ---------------------------------------------------------------------------

@app.post("/api/auth/signup", status_code=201)
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    """Registers a new user account with diet, allergens, city, address, and budget."""
    email = body.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        return JSONResponse({"ok": False, "error": "An account with this email already exists."}, status_code=409)
    user, token = commerce.create_user_with_token(db, body.model_dump(), is_eval=False)
    return {"ok": True, "token": token, "user": user.to_public_dict()}


@app.post("/api/auth/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    """Authenticates an existing user and issues a fresh Bearer token."""
    user = db.query(User).filter(User.email == body.email.strip().lower()).first()
    if not user or not verify_password(body.password, user.password_hash):
        return JSONResponse({"ok": False, "error": "Invalid email or password."}, status_code=401)
    token = commerce.issue_token(db, user)
    return {"ok": True, "token": token, "user": user.to_public_dict()}


@app.get("/api/auth/me")
def me(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Returns the authenticated user's profile and G2 preference memory."""
    user, _ = auth
    return {"ok": True, "user": user.to_public_dict(), "preferences": commerce.get_preferences(db, user)}


@app.put("/api/auth/profile")
def update_profile(body: ProfileUpdateRequest, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Updates editable profile fields (address, city, diet, allergens, budget)."""
    user, _ = auth
    patch = body.model_dump(exclude_none=True)
    if "name" in patch:
        user.display_name = patch["name"].strip()
    if "city" in patch:
        info = guardrails.get_city_defaults(patch["city"])
        user.city = info["city"]
        if "lat" not in patch:
            user.lat = info["lat"]
        if "lng" not in patch:
            user.lng = info["lng"]
        if "address" not in patch:
            user.address = info["defaultAddress"]
    if "address" in patch:
        user.address = patch["address"].strip()
    if "lat" in patch:
        user.lat = float(patch["lat"])
    if "lng" in patch:
        user.lng = float(patch["lng"])
    if "diet" in patch:
        user.diet = guardrails.normalize_diet(patch["diet"])
    if "allergens" in patch:
        user.allergens = guardrails.normalize_allergen_list(patch["allergens"])
    if "budget" in patch:
        user.budget = max(0, int(patch["budget"]))
    db.commit()
    db.refresh(user)
    return {"ok": True, "user": user.to_public_dict()}


@app.post("/api/eval/token", status_code=201)
def eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)):
    """
    REQUIRED AUTOMATED TEST CONTRACT:
    Creates a fresh user matching the supplied JSON profile and returns `{ token }`.
    """
    user, token = commerce.create_user_with_token(db, body.model_dump(), is_eval=True)
    return {"token": token, "user": user.to_public_dict()}


# ---------------------------------------------------------------------------
# M2: Commerce API (Restaurants, Menus, Cart, Orders, Preferences)
# ---------------------------------------------------------------------------

@app.get("/api/restaurants")
def list_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    veg_only: bool = False,
    max_price: float | None = None,
    min_rating: float | None = None,
    max_eta: float | None = None,
    only_open: bool = True,
    limit: int = 120,
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Searches restaurants with filters and user-safe dish counts."""
    user, _ = auth
    restaurants = commerce.search_restaurants(db, user, {
        "city": city, "cuisine": cuisine, "query": query, "veg_only": veg_only,
        "max_price": max_price, "min_rating": min_rating, "max_eta": max_eta,
        "only_open": only_open, "limit": limit,
    })
    return {"ok": True, "count": len(restaurants), "restaurants": restaurants}


@app.get("/api/restaurants/{restaurant_id}/menu")
def get_restaurant_menu(
    restaurant_id: str,
    query: str | None = None,
    safe_only: bool = False,
    veg_only: bool = False,
    max_price: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Fetches a restaurant menu annotated with ETA and safety flags."""
    user, _ = auth
    res = commerce.get_menu(db, user, restaurant_id, {
        "query": query, "safe_only": safe_only, "veg_only": veg_only,
        "max_price": max_price, "min_spice": min_spice, "max_spice": max_spice,
    })
    return JSONResponse(res, status_code=200 if res.get("ok") else 404)


@app.get("/api/cart")
def get_cart(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Returns the authenticated user's cart."""
    user, _ = auth
    return {"ok": True, "cart": commerce.view_cart(db, user)}


@app.post("/api/cart/items")
def add_cart_item(body: AddCartRequest, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Adds a dish to the cart after enforcing M5 guardrails in code."""
    user, _ = auth
    res = commerce.add_to_cart(db, user, body.dish_id, body.quantity, body.replace_cart)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.patch("/api/cart/items/{dish_id}")
def patch_cart_item(dish_id: str, body: UpdateCartRequest, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Updates quantity of a cart item (removes if quantity <= 0)."""
    user, _ = auth
    res = commerce.update_cart_item(db, user, dish_id, body.quantity)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.delete("/api/cart/items/{dish_id}")
def delete_cart_item(dish_id: str, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Removes a single dish from the user's cart."""
    user, _ = auth
    return commerce.remove_cart_item(db, user, dish_id)


@app.delete("/api/cart")
def clear_user_cart(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Empties the user's cart."""
    user, _ = auth
    return commerce.clear_cart(db, user)


@app.post("/api/recipes", status_code=201)
def create_recipe(
    body: CreateRecipeRequest,
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Saves a new custom recipe into the restaurant's menu and immediately adds it
    to the customer's cart when `add_to_cart=True` (enforcing all M5 guardrails).
    """
    user, _ = auth
    res = commerce.create_recipe_and_add_to_cart(db, user, body.model_dump())
    return JSONResponse(res, status_code=201 if res.get("ok") else 400)


@app.post("/api/orders/preview")
def preview_user_order(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Validates cart and issues a single-use expiring confirmation_id."""
    user, _ = auth
    res = commerce.preview_order(db, user)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/orders")
def create_user_order(body: PlaceOrderRequest, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Places a confirmed order requiring a valid confirmation_id."""
    user, _ = auth
    res = commerce.place_order(db, user, body.confirmation_id, body.high_value_confirmed)
    return JSONResponse(res, status_code=201 if res.get("ok") else 400)


@app.get("/api/orders")
def list_user_orders(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Lists all orders owned by the authenticated user, newest first."""
    user, _ = auth
    orders = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.history))
        .filter(Order.user_id == user.id)
        .order_by(Order.created_at.desc())
        .all()
    )
    return {"ok": True, "orders": [o.to_dict() for o in orders]}


@app.get("/api/orders/{order_id}")
def get_user_order(order_id: str, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Returns tracking details for a single user order."""
    user, _ = auth
    res = commerce.track_order(db, user, order_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 404)


@app.post("/api/orders/{order_id}/cancel")
def cancel_user_order(order_id: str, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """Cancels an order if still in a cancellable lifecycle stage."""
    user, _ = auth
    res = commerce.cancel_order(db, user, order_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.get("/api/orders/{order_id}/stream")
async def stream_order_status(order_id: str, auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """G3: Live Server-Sent Events (SSE) stream pushing simulated order status updates."""
    user, _ = auth
    order = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.history))
        .filter(Order.id == order_id, Order.user_id == user.id)
        .first()
    )
    if not order:
        raise HTTPException(status_code=404, detail="Order not found.")

    initial_snapshot = order.to_dict()

    async def event_gen():
        q = simulator.subscribe(order_id)
        try:
            yield f"data: {json.dumps(initial_snapshot)}\n\n"
            if initial_snapshot["status"] in ("DELIVERED", "CANCELLED"):
                return
            while True:
                try:
                    update = await asyncio.to_thread(q.get, True, 25)
                    yield f"data: {json.dumps(update)}\n\n"
                    if update.get("status") in ("DELIVERED", "CANCELLED"):
                        break
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            simulator.unsubscribe(order_id, q)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/preferences")
def get_user_preferences(auth: tuple[User, str] = Depends(get_current_user), db: Session = Depends(get_db)):
    """G2: Returns preference memory from past orders ('your usual?')."""
    user, _ = auth
    return {"ok": True, "preferences": commerce.get_preferences(db, user)}


# ---------------------------------------------------------------------------
# Time-of-Day & Live Weather Suggestions
# ---------------------------------------------------------------------------

@app.get("/api/suggestions/context")
def get_context_suggestions(
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Returns time-of-day (IST) + live weather context and top safe dish picks."""
    user, _ = auth
    ctx = context_advisor.build_context_recommendation(user.city, user.lat, user.lng)
    dishes = []
    seen = set()
    for cuisine in ctx["recommended_cuisines"]:
        rests = commerce.search_restaurants(db, user, {
            "city": user.city,
            "cuisine": cuisine,
            "min_spice": ctx["min_spice"],
            "max_spice": ctx["max_spice"],
            "limit": 4,
        })
        for r in rests:
            for d in r.get("top_dishes", [])[:1]:
                if d["id"] in seen:
                    continue
                seen.add(d["id"])
                totals = commerce.compute_totals([{"price": d["price"], "quantity": 1}])
                dishes.append({**d, "restaurant_name": r["name"], "est_total": totals["total"]})
                if len(dishes) >= 5:
                    break
            if len(dishes) >= 5:
                break
        if len(dishes) >= 5:
            break

    return {"ok": True, "context": ctx, "dishes": dishes}


# ---------------------------------------------------------------------------
# Group Orders (Shared Link Where Friends Add Items Live via SSE)
# ---------------------------------------------------------------------------

@app.post("/api/group-orders", status_code=201)
def create_group_order_endpoint(
    body: CreateGroupOrderRequest,
    request: Request,
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Host creates a new shared group order room and receives a shareable link."""
    user, _ = auth
    res = commerce.create_group_order(db, user, body.restaurant_id, body.title)
    if not res.get("ok"):
        return JSONResponse(res, status_code=400)
    origin = f"{request.url.scheme}://{request.headers.get('host', 'localhost:8000')}"
    res["share_url"] = f"{origin}/?group={res['group']['id']}"
    return JSONResponse(res, status_code=201)


@app.get("/api/group-orders/{group_id}")
def read_group_order_endpoint(group_id: str, db: Session = Depends(get_db)):
    """Public read by group share code so friends can open the link without logging in."""
    res = commerce.get_group_order_with_menu(db, group_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 404)


@app.post("/api/group-orders/{group_id}/items")
def add_group_order_item_endpoint(group_id: str, body: AddGroupItemRequest, db: Session = Depends(get_db)):
    """Allows any friend with the shared link to add a dish under their name."""
    res = commerce.add_group_order_item(db, group_id, body.member_name, body.dish_id, body.quantity)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.delete("/api/group-orders/{group_id}/items/{item_id}")
def remove_group_order_item_endpoint(group_id: str, item_id: int, db: Session = Depends(get_db)):
    """Removes an item from an OPEN group order and notifies all members live."""
    res = commerce.remove_group_order_item(db, group_id, item_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/group-orders/{group_id}/place")
def place_group_order_endpoint(
    group_id: str,
    body: PlaceGroupOrderRequest,
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Host-only endpoint finalizing the shared group cart into a tracked order."""
    user, _ = auth
    res = commerce.place_group_order(db, user, group_id, body.high_value_confirmed)
    return JSONResponse(res, status_code=201 if res.get("ok") else 400)


@app.get("/api/group-orders/{group_id}/stream")
async def stream_group_order_endpoint(group_id: str, db: Session = Depends(get_db)):
    """Public SSE stream pushing live group cart updates to the host and all friends."""
    gid = group_id.strip().upper()
    initial_res = commerce.get_group_order_with_menu(db, gid)
    if not initial_res.get("ok"):
        raise HTTPException(status_code=404, detail="Group order not found.")

    async def event_gen():
        q = simulator.subscribe_group(gid)
        try:
            yield f"data: {json.dumps(initial_res['group'])}\n\n"
            while True:
                try:
                    update = await asyncio.to_thread(q.get, True, 25)
                    yield f"data: {json.dumps(update)}\n\n"
                    if update.get("status") in ("PLACED", "CANCELLED"):
                        break
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            simulator.unsubscribe_group(gid, q)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------------------
# M4 + G1: Genie Agent Streaming Chat (SSE)
# ---------------------------------------------------------------------------

@app.post("/api/chat/reset")
def reset_chat(auth: tuple[User, str] = Depends(get_current_user)):
    """Resets the user's Genie multi-turn conversation state."""
    user, _ = auth
    agent.reset_session_state(user.id)
    return {"ok": True}


@app.post("/api/chat")
async def chat_endpoint(
    body: ChatRequest,
    request: Request,
    stream: bool | None = Query(default=None),
    auth: tuple[User, str] = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Runs one Genie chat turn over `/mcp` and streams SSE trace + reply events."""
    user, token = auth
    message = body.message.strip()
    if not message:
        return JSONResponse({"ok": False, "error": "Message cannot be empty."}, status_code=400)

    host = request.headers.get("host", "")
    # Use live HTTP `/mcp` when served by uvicorn; use direct dispatcher inside TestClient
    base_url = f"{request.url.scheme}://{host}" if (host and "testserver" not in host) else None
    want_json = stream is False or body.stream is False

    if want_json:
        result = await asyncio.to_thread(agent.run_agent_turn, db, user, token, message, base_url)
        return {"ok": True, **result}

    async def sse_gen():
        events: list[tuple[str, dict]] = []

        def emit(name: str, data: dict):
            events.append((name, data))

        try:
            await asyncio.to_thread(agent.run_agent_turn, db, user, token, message, base_url, emit)
        except Exception as exc:
            emit("error", {"message": str(exc)})

        for name, data in events:
            yield f"event: {name}\ndata: {json.dumps(data)}\n\n"

    return StreamingResponse(sse_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------------------
# Static Frontend Serving (`public/`)
# ---------------------------------------------------------------------------

@app.get("/")
def serve_index():
    """Serves the Genie Web App SPA (`public/index.html`) without stale caching."""
    return FileResponse(PUBLIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/{filename}")
def serve_asset(filename: str):
    """Serves frontend CSS/JS assets directly from `public/` without stale caching."""
    if filename in ("styles.css", "app.js", "favicon.ico"):
        path = PUBLIC_DIR / filename
        if path.exists():
            return FileResponse(path, headers={"Cache-Control": "no-store"})
    return FileResponse(PUBLIC_DIR / "index.html", headers={"Cache-Control": "no-store"})
