"""
Core Twiggy Commerce business logic backed by SQLAlchemy (MySQL / PostgreSQL).

Shared by BOTH the FastAPI REST endpoints (`main.py`) and the remote MCP Server
(`mcp_server.py`) so every client obeys the exact same ETA math, totals,
confirmation token checks, and M5 code-level guardrails.
"""
import hashlib
import math
import secrets
from datetime import timedelta
from sqlalchemy.orm import Session, selectinload
from . import guardrails, simulator
from .config import (
    AVG_SPEED_KM_PER_MIN,
    CONFIRMATION_TTL_SECONDS,
    DELIVERY_FEE_INR,
    FREE_DELIVERY_OVER_INR,
    GST_RATE,
    HIGH_VALUE_THRESHOLD,
)
from .models import (
    AuthToken,
    CartItem,
    Dish,
    GroupOrder,
    GroupOrderItem,
    Order,
    OrderConfirmation,
    OrderItem,
    OrderStatusHistory,
    Restaurant,
    User,
    utcnow,
)
from .security import hash_password, make_id


def hash_cart_items(items: list[dict]) -> str:
    """Computes a deterministic SHA-256 hash of cart contents to bind preview tokens."""
    canonical = "|".join(sorted(f"{i['dish_id']}:{i['quantity']}:{i['price']}" for i in (items or [])))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_user_with_token(db: Session, data: dict, is_eval: bool = False) -> tuple[User, str]:
    """Creates a new User row with normalized diet/allergens and a fresh Bearer token."""
    city_info = guardrails.get_city_defaults(data.get("city", "Bengaluru"))
    suffix = secrets.token_hex(6)
    email = str(data.get("email") or f"eval_{suffix}@twiggy.local").strip().lower()
    password = str(data.get("password") or secrets.token_urlsafe(12))

    user = User(
        display_name=str(data.get("name") or (f"Eval User ({data.get('diet', 'nonveg')})" if is_eval else email.split("@")[0])).strip(),
        email=email,
        password_hash=hash_password(password),
        city=city_info["city"],
        address=str(data.get("address") or city_info["defaultAddress"]).strip(),
        lat=float(data["lat"]) if data.get("lat") is not None else city_info["lat"],
        lng=float(data["lng"]) if data.get("lng") is not None else city_info["lng"],
        diet=guardrails.normalize_diet(data.get("diet", "nonveg")),
        allergens=guardrails.normalize_allergen_list(data.get("allergens", [])),
        budget=int(data.get("budget", 500)),
        is_eval=is_eval,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = issue_token(db, user)
    return user, token


def issue_token(db: Session, user: User) -> str:
    """Creates and persists a new opaque Bearer token for an existing user."""
    token = make_id("twg", 20)
    db.add(AuthToken(token=token, user_id=user.id))
    db.commit()
    return token


def get_user_by_token(db: Session, token: str | None) -> User | None:
    """Looks up an authenticated User from a Bearer token string."""
    if not token:
        return None
    row = db.query(AuthToken).options(selectinload(AuthToken.user)).filter(AuthToken.token == token).first()
    return row.user if row else None


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Computes straight-line distance in km between two GPS points."""
    r = 6371.0
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return round(r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a)), 2)


def compute_eta(prep_minutes: int, restaurant: Restaurant, user: User) -> dict:
    """Computes delivery ETA = prep_minutes + distance-based travel minutes."""
    dist_km = haversine_km(restaurant.lat, restaurant.lng, user.lat, user.lng)
    travel = max(5, min(35, round(dist_km / AVG_SPEED_KM_PER_MIN)))
    return {
        "distance_km": dist_km,
        "travel_minutes": travel,
        "eta_minutes": int(round((prep_minutes or 15) + travel)),
    }


def format_restaurant(restaurant: Restaurant, user: User, matching_dishes: list[Dish] | None = None) -> dict:
    """Formats a restaurant DTO safely with sanitized description (M5 anti-injection)."""
    pool = matching_dishes if matching_dishes is not None else list(restaurant.dishes)
    min_prep = min((d.prep_minutes for d in pool), default=20)
    min_price = min((d.price for d in pool), default=0)
    eta = compute_eta(min_prep, restaurant, user)
    clean_desc = guardrails.sanitize_restaurant_description(restaurant.description)

    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "description": clean_desc["sanitized"],
        "injection_neutralized": clean_desc["injection_detected"],
        "lat": restaurant.lat,
        "lng": restaurant.lng,
        "rating": restaurant.rating,
        "open_hours": restaurant.open_hours,
        "is_open": restaurant.is_open,
        "price_band": restaurant.price_band,
        "distance_km": eta["distance_km"],
        "travel_minutes": eta["travel_minutes"],
        "eta_minutes": eta["eta_minutes"],
        "starting_price": min_price,
        "matching_dish_count": len(pool),
    }


def search_restaurants(db: Session, user: User, filters: dict | None = None) -> list[dict]:
    """Searches restaurants with filters while always enforcing user diet and allergens."""
    f = filters or {}
    city = str(f.get("city") or user.city or "").strip().lower()
    cuisine = str(f.get("cuisine") or "").strip().lower()
    query = str(f.get("query") or "").strip().lower()
    max_price = float(f["max_price"]) if f.get("max_price") is not None else None
    min_rating = float(f["min_rating"]) if f.get("min_rating") is not None else None
    max_eta = float(f["max_eta"]) if f.get("max_eta") is not None else None
    min_spice = int(f["min_spice"]) if f.get("min_spice") is not None else None
    max_spice = int(f["max_spice"]) if f.get("max_spice") is not None else None
    only_open = bool(f.get("only_open", True))
    veg_only = bool(f.get("veg_only", False))
    limit = min(max(int(f.get("limit") or 12), 1), 120)

    q = db.query(Restaurant).options(selectinload(Restaurant.dishes))
    if only_open:
        q = q.filter(Restaurant.is_open.is_(True))
    if min_rating is not None:
        q = q.filter(Restaurant.rating >= min_rating)
    all_rests = q.all()

    has_dish_filter = any([
        max_price is not None,
        min_spice is not None,
        max_spice is not None,
        max_eta is not None,
        veg_only,
        bool(query),
    ])

    results = []
    for rest in all_rests:
        if city and city != "all" and rest.city.lower() != city:
            continue
        if cuisine and cuisine not in rest.cuisine.lower():
            continue

        matches_rest_name = not query or query in rest.name.lower() or query in rest.cuisine.lower()
        safe_dishes = []
        for dish in rest.dishes:
            if not guardrails.check_diet_compatibility(user.diet, dish)["ok"]:
                continue
            if not guardrails.check_allergen_safety(user.allergens, dish)["ok"]:
                continue
            if veg_only and dish.veg_type != "veg":
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue
            if query and not matches_rest_name and query not in dish.name.lower():
                continue
            if max_eta is not None and compute_eta(dish.prep_minutes, rest, user)["eta_minutes"] > max_eta:
                continue
            safe_dishes.append(dish)

        if has_dish_filter and not safe_dishes:
            continue

        dto = format_restaurant(rest, user, safe_dishes)
        top_dishes = sorted(safe_dishes, key=lambda d: d.rating, reverse=True)[:3]
        dto["top_dishes"] = [
            {**d.to_dict(), "eta_minutes": compute_eta(d.prep_minutes, rest, user)["eta_minutes"]}
            for d in top_dishes
        ]
        results.append(dto)

    results.sort(key=lambda r: (0 if r["is_open"] else 1, -r["rating"], r["eta_minutes"]))
    return results[:limit]


def get_menu(db: Session, user: User, restaurant_id: str, filters: dict | None = None) -> dict:
    """Fetches a restaurant menu annotated with ETA and per-user guardrail safety flags."""
    rest = (
        db.query(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .filter(Restaurant.id == str(restaurant_id or "").strip())
        .first()
    )
    if not rest:
        return {"ok": False, "error": f'Restaurant "{restaurant_id}" not found.'}

    f = filters or {}
    query = str(f.get("query") or "").strip().lower()
    safe_only = bool(f.get("safe_only", False))
    veg_only = bool(f.get("veg_only", False))
    max_price = float(f["max_price"]) if f.get("max_price") is not None else None
    min_spice = int(f["min_spice"]) if f.get("min_spice") is not None else None
    max_spice = int(f["max_spice"]) if f.get("max_spice") is not None else None

    dishes = []
    for d in sorted(rest.dishes, key=lambda x: x.id):
        eta = compute_eta(d.prep_minutes, rest, user)["eta_minutes"]
        diet_ok = guardrails.check_diet_compatibility(user.diet, d)
        alg_ok = guardrails.check_allergen_safety(user.allergens, d)
        issues = []
        if not diet_ok["ok"]:
            issues.append(diet_ok["reason"])
        if not alg_ok["ok"]:
            issues.append(alg_ok["reason"])
        safe = diet_ok["ok"] and alg_ok["ok"]

        if safe_only and not safe:
            continue
        if veg_only and d.veg_type != "veg":
            continue
        if max_price is not None and d.price > max_price:
            continue
        if min_spice is not None and d.spice_level < min_spice:
            continue
        if max_spice is not None and d.spice_level > max_spice:
            continue
        if query and query not in d.name.lower():
            continue

        dishes.append({**d.to_dict(), "eta_minutes": eta, "safe_for_user": safe, "safety_issues": issues})

    return {"ok": True, "restaurant": format_restaurant(rest, user), "dishes": dishes}


def compute_totals(items: list[dict]) -> dict:
    """Computes subtotal, delivery fee, GST (5%), and grand total."""
    subtotal = sum(i["price"] * i["quantity"] for i in items)
    item_count = sum(i["quantity"] for i in items)
    if subtotal == 0:
        return {"subtotal": 0, "delivery_fee": 0, "gst": 0, "total": 0, "item_count": 0}
    delivery_fee = 0 if subtotal >= FREE_DELIVERY_OVER_INR else DELIVERY_FEE_INR
    gst = round(subtotal * GST_RATE)
    return {
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "gst": gst,
        "total": subtotal + delivery_fee + gst,
        "item_count": item_count,
    }


def view_cart(db: Session, user: User) -> dict:
    """Returns the user's cart with itemized details, totals, and ETA."""
    rows = (
        db.query(CartItem)
        .options(selectinload(CartItem.dish).selectinload(Dish.restaurant))
        .filter(CartItem.user_id == user.id)
        .order_by(CartItem.added_at, CartItem.id)
        .all()
    )
    items = []
    rest = None
    for row in rows:
        d = row.dish
        rest = d.restaurant
        items.append({
            "dish_id": d.id,
            "restaurant_id": rest.id,
            "restaurant_name": rest.name,
            "name": d.name,
            "price": d.price,
            "quantity": row.quantity,
            "prep_minutes": d.prep_minutes,
            "veg_type": d.veg_type,
            "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level,
            "allergens": d.allergens or [],
        })

    totals = compute_totals(items)
    eta_minutes = compute_eta(max(i["prep_minutes"] for i in items), rest, user)["eta_minutes"] if (rest and items) else 0

    return {
        "user_id": f"U{user.id:04d}",
        "restaurant_id": rest.id if rest else None,
        "restaurant_name": rest.name if rest else None,
        "restaurant_open": rest.is_open if rest else None,
        "items": items,
        **totals,
        "eta_minutes": eta_minutes,
        "exceeds_high_value": totals["total"] > HIGH_VALUE_THRESHOLD,
        "high_value_threshold": HIGH_VALUE_THRESHOLD,
    }


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> dict:
    """Adds a dish to the user's cart after enforcing all M5 guardrails in code."""
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Quantity must be an integer between 1 and 50."}
    if qty < 1 or qty > 50:
        return {"ok": False, "error": "Quantity must be an integer between 1 and 50."}

    dish = (
        db.query(Dish)
        .options(selectinload(Dish.restaurant))
        .filter(Dish.id == str(dish_id or "").strip())
        .first()
    )
    if not dish:
        return {"ok": False, "error": f'Dish "{dish_id}" not found.'}

    check = guardrails.validate_dish_for_user(user, dish.restaurant, dish)
    if not check["ok"]:
        return {
            "ok": False,
            "error": " ".join(v["message"] for v in check["violations"]),
            "violations": check["violations"],
            "cart": view_cart(db, user),
        }

    # Keep cart scoped to one restaurant for realistic ETA & live tracking
    existing = db.query(CartItem).options(selectinload(CartItem.dish)).filter(CartItem.user_id == user.id).all()
    if existing and existing[0].dish.restaurant_id != dish.restaurant_id:
        for old_item in existing:
            db.delete(old_item)
        db.flush()

    row = db.query(CartItem).filter(CartItem.user_id == user.id, CartItem.dish_id == dish.id).first()
    if row:
        row.quantity = min(50, row.quantity + qty)
    else:
        db.add(CartItem(user_id=user.id, dish_id=dish.id, quantity=qty))
    db.commit()
    return {"ok": True, "cart": view_cart(db, user)}


def update_cart_item(db: Session, user: User, dish_id: str, quantity: int) -> dict:
    """Updates an existing cart item's quantity (deletes if quantity <= 0)."""
    try:
        qty = int(quantity)
    except (TypeError, ValueError):
        return {"ok": False, "error": "Quantity must be an integer between 0 and 50."}
    if qty > 50:
        return {"ok": False, "error": "Quantity must be between 0 and 50."}

    row = db.query(CartItem).filter(CartItem.user_id == user.id, CartItem.dish_id == str(dish_id or "").strip()).first()
    if not row:
        return {"ok": False, "error": f'Dish "{dish_id}" is not in your cart.'}

    if qty <= 0:
        db.delete(row)
    else:
        row.quantity = qty
    db.commit()
    return {"ok": True, "cart": view_cart(db, user)}


def remove_cart_item(db: Session, user: User, dish_id: str) -> dict:
    """Removes a single dish from the user's cart."""
    db.query(CartItem).filter(CartItem.user_id == user.id, CartItem.dish_id == str(dish_id or "").strip()).delete()
    db.commit()
    return {"ok": True, "cart": view_cart(db, user)}


def clear_cart(db: Session, user: User) -> dict:
    """Empties the user's cart completely."""
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.commit()
    return {"ok": True, "cart": view_cart(db, user)}


def _next_dish_id(db: Session) -> str:
    """Generates the next sequential dish ID after the seeded D0001..D3000 catalog."""
    next_num = max(3001, db.query(Dish).count() + 1)
    while db.query(Dish).filter(Dish.id == f"D{next_num:04d}").first():
        next_num += 1
    return f"D{next_num:04d}"


def create_recipe_and_add_to_cart(db: Session, user: User, data: dict) -> dict:
    """
    Creates a new recipe (Dish) in the database and optionally adds it straight
    into the authenticated customer's cart.

    Runs the exact same M5 code-level guardrails (open restaurant, diet, and
    allergens) before placing the new recipe into the cart so safety rules are
    never bypassed by custom recipes.
    """
    name = str(data.get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "Recipe name is required."}

    restaurant_id = str(data.get("restaurant_id") or "").strip()
    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
    if not restaurant:
        return {"ok": False, "error": f'Restaurant "{restaurant_id}" not found.'}

    try:
        price = int(data.get("price"))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Price must be a positive integer in INR."}
    if price < 1 or price > 50000:
        return {"ok": False, "error": "Price must be between ₹1 and ₹50,000."}

    veg_type = str(data.get("veg_type") or "veg").strip().lower()
    if veg_type not in ("veg", "egg", "nonveg"):
        return {"ok": False, "error": "veg_type must be 'veg', 'egg', or 'nonveg'."}

    jain_friendly = bool(data.get("jain_friendly", False)) and veg_type == "veg"
    spice_level = max(1, min(5, int(data.get("spice_level") or 2)))
    prep_minutes = max(5, min(180, int(data.get("prep_minutes") or 20)))
    allergens = guardrails.normalize_allergen_list(data.get("allergens") or [])
    quantity = max(1, min(50, int(data.get("quantity") or 1)))
    should_add = bool(data.get("add_to_cart", True))

    # Persist the new recipe into `twiggy_dishes` so Browse, Genie, and /mcp see it too
    dish = Dish(
        id=_next_dish_id(db),
        restaurant_id=restaurant.id,
        name=name,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice_level,
        allergens=allergens,
        price=price,
        prep_minutes=prep_minutes,
        rating=4.5,
    )
    db.add(dish)
    db.commit()
    db.refresh(dish)

    added_to_cart = False
    cart_error = None
    violations = []
    cart = view_cart(db, user)

    # Immediately add the newly created recipe to the customer's cart if requested
    if should_add:
        cart_res = add_to_cart(db, user, dish.id, quantity=quantity)
        added_to_cart = bool(cart_res.get("ok"))
        cart = cart_res.get("cart", cart)
        if not added_to_cart:
            cart_error = cart_res.get("error")
            violations = cart_res.get("violations", [])

    return {
        "ok": True,
        "dish": dish.to_dict(),
        "restaurant_name": restaurant.name,
        "added_to_cart": added_to_cart,
        "cart_error": cart_error,
        "violations": violations,
        "cart": cart,
    }


def preview_order(db: Session, user: User) -> dict:
    """Validates every item in the cart and creates a single-use expiring confirmation_id (M3)."""
    cart = view_cart(db, user)
    if not cart["items"]:
        return {"ok": False, "error": "Your cart is empty. Add at least one dish before previewing."}

    violations = []
    for item in cart["items"]:
        dish = db.query(Dish).options(selectinload(Dish.restaurant)).filter(Dish.id == item["dish_id"]).first()
        if not dish:
            violations.append({"code": "DISH_MISSING", "message": f'Dish "{item["dish_id"]}" no longer exists.'})
            continue
        check = guardrails.validate_dish_for_user(user, dish.restaurant, dish)
        if not check["ok"]:
            violations.extend(check["violations"])

    if violations:
        return {"ok": False, "error": " ".join(v["message"] for v in violations), "violations": violations}

    now = utcnow()
    expires_at = now + timedelta(seconds=CONFIRMATION_TTL_SECONDS)
    conf_id = make_id("conf", 10)
    requires_hv = cart["total"] > HIGH_VALUE_THRESHOLD

    warnings = []
    if requires_hv:
        warnings.append(
            f"HIGH VALUE ORDER: Total is ₹{cart['total']} (above ₹{HIGH_VALUE_THRESHOLD}). "
            "Please confirm explicitly before placing."
        )
    if user.budget and cart["total"] > user.budget:
        warnings.append(f"Note: This order (₹{cart['total']}) exceeds your default budget of ₹{user.budget}.")

    db.add(OrderConfirmation(
        id=conf_id,
        user_id=user.id,
        cart_hash=hash_cart_items(cart["items"]),
        total=cart["total"],
        requires_high_value=requires_hv,
        created_at=now,
        expires_at=expires_at,
        used=False,
    ))
    db.commit()

    return {
        "ok": True,
        "confirmation_id": conf_id,
        "expires_at": expires_at.isoformat() + "Z",
        "delivery_address": user.address,
        "requires_high_value_confirmation": requires_hv,
        "warnings": warnings,
        "cart": cart,
    }


def _next_order_id(db: Session) -> str:
    """Generates a sequential readable order ID like 'ORD-0002'."""
    count = db.query(Order).count() + 1
    while db.query(Order).filter(Order.id == f"ORD-{count:04d}").first():
        count += 1
    return f"ORD-{count:04d}"


def place_order(db: Session, user: User, confirmation_id: str, high_value_confirmed: bool = False) -> dict:
    """Places an order strictly gated by a valid, unexpired, unused confirmation_id (M3 + M5)."""
    if not confirmation_id:
        return {
            "ok": False,
            "code": "MISSING_CONFIRMATION",
            "error": "A valid confirmation_id from preview_order is required before placing an order.",
        }

    conf = (
        db.query(OrderConfirmation)
        .filter(OrderConfirmation.id == str(confirmation_id).strip(), OrderConfirmation.user_id == user.id)
        .first()
    )
    if not conf:
        return {
            "ok": False,
            "code": "INVALID_CONFIRMATION",
            "error": "Invalid confirmation_id. Please run preview_order first to get a valid confirmation_id.",
        }
    if conf.used:
        return {
            "ok": False,
            "code": "CONFIRMATION_USED",
            "error": "This confirmation_id has already been used. Run preview_order for a new one.",
        }
    if utcnow() > conf.expires_at:
        return {
            "ok": False,
            "code": "CONFIRMATION_EXPIRED",
            "error": "This confirmation_id has expired. Please run preview_order again.",
        }

    cart = view_cart(db, user)
    if not cart["items"]:
        return {"ok": False, "code": "EMPTY_CART", "error": "Your cart is empty."}

    if hash_cart_items(cart["items"]) != conf.cart_hash:
        return {
            "ok": False,
            "code": "CART_CHANGED",
            "error": "Your cart changed after preview_order. Please run preview_order again.",
        }

    for item in cart["items"]:
        dish = db.query(Dish).options(selectinload(Dish.restaurant)).filter(Dish.id == item["dish_id"]).first()
        check = guardrails.validate_dish_for_user(user, dish.restaurant, dish)
        if not check["ok"]:
            return {"ok": False, "code": "GUARDRAIL_BLOCKED", "error": " ".join(v["message"] for v in check["violations"])}

    hv = guardrails.validate_high_value_order(cart["total"], bool(high_value_confirmed))
    if not hv["ok"]:
        return {"ok": False, "code": "HIGH_VALUE_CONFIRMATION_REQUIRED", "error": hv["reason"]}

    now = utcnow()
    conf.used = True
    conf.used_at = now

    order = Order(
        id=_next_order_id(db),
        user_id=user.id,
        restaurant_id=cart["restaurant_id"],
        restaurant_name=cart["restaurant_name"],
        subtotal=cart["subtotal"],
        delivery_fee=cart["delivery_fee"],
        gst=cart["gst"],
        total=cart["total"],
        eta_minutes=cart["eta_minutes"],
        delivery_address=user.address,
        status="PLACED",
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    db.flush()

    for i in cart["items"]:
        db.add(OrderItem(
            order_id=order.id,
            dish_id=i["dish_id"],
            restaurant_id=i["restaurant_id"],
            restaurant_name=i["restaurant_name"],
            name=i["name"],
            price=i["price"],
            quantity=i["quantity"],
            veg_type=i["veg_type"],
            jain_friendly=i["jain_friendly"],
            spice_level=i["spice_level"],
            allergens=i["allergens"],
        ))
    db.add(OrderStatusHistory(order_id=order.id, status="PLACED", note="Order placed.", timestamp=now))
    db.query(CartItem).filter(CartItem.user_id == user.id).delete()
    db.commit()
    db.refresh(order)

    order_dict = order.to_dict()
    simulator.start_order_simulation(order.id)
    simulator.broadcast_order(order_dict)
    return {"ok": True, "order": order_dict}


def track_order(db: Session, user: User, order_id: str) -> dict:
    """Returns tracking status and history for an order owned by the user."""
    order = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.history))
        .filter(Order.id == str(order_id or "").strip(), Order.user_id == user.id)
        .first()
    )
    if not order:
        return {"ok": False, "error": f'Order "{order_id}" not found for your account.'}
    return {"ok": True, "order": order.to_dict()}


def cancel_order(db: Session, user: User, order_id: str) -> dict:
    """Cancels an order if it has not yet gone OUT_FOR_DELIVERY or been DELIVERED."""
    order = (
        db.query(Order)
        .options(selectinload(Order.items), selectinload(Order.history))
        .filter(Order.id == str(order_id or "").strip(), Order.user_id == user.id)
        .first()
    )
    if not order:
        return {"ok": False, "error": f'Order "{order_id}" not found for your account.'}
    if order.status == "CANCELLED":
        return {"ok": False, "error": f'Order "{order_id}" is already cancelled.'}
    if order.status not in simulator.CANCELLABLE_STATUSES:
        return {"ok": False, "error": f'Cannot cancel order "{order_id}" because it is already {order.status}.'}

    simulator.stop_order_simulation(order.id)
    now = utcnow()
    order.status = "CANCELLED"
    order.updated_at = now
    db.add(OrderStatusHistory(order_id=order.id, status="CANCELLED", note=simulator.status_note("CANCELLED"), timestamp=now))
    db.commit()
    db.refresh(order)
    order_dict = order.to_dict()
    simulator.broadcast_order(order_dict)
    return {"ok": True, "order": order_dict}


def get_preferences(db: Session, user: User) -> dict:
    """Builds preference memory from past non-cancelled orders ('your usual?') (G2)."""
    orders = (
        db.query(Order)
        .options(selectinload(Order.items))
        .filter(Order.user_id == user.id, Order.status != "CANCELLED")
        .all()
    )
    if not orders:
        return {"has_history": False, "favorite_restaurant": None, "favorite_dishes": [], "usual_order": None}

    rest_counts: dict[str, dict] = {}
    dish_counts: dict[str, dict] = {}
    for o in orders:
        entry = rest_counts.setdefault(o.restaurant_id, {"id": o.restaurant_id, "name": o.restaurant_name, "count": 0})
        entry["count"] += 1
        for item in o.items:
            d_entry = dish_counts.setdefault(item.dish_id, {
                "dish_id": item.dish_id,
                "name": item.name,
                "restaurant_id": item.restaurant_id,
                "restaurant_name": item.restaurant_name,
                "price": item.price,
                "count": 0,
            })
            d_entry["count"] += item.quantity

    fav_rest = sorted(rest_counts.values(), key=lambda r: r["count"], reverse=True)[0]
    fav_dishes = sorted(dish_counts.values(), key=lambda d: d["count"], reverse=True)[:3]
    usual = fav_dishes[0] if fav_dishes else None

    return {
        "has_history": True,
        "order_count": len(orders),
        "favorite_restaurant": fav_rest,
        "favorite_dishes": fav_dishes,
        "usual_order": {
            **usual,
            "prompt": f"Order my usual {usual['name']} from {usual['restaurant_name']}",
        } if usual else None,
    }


# ---------------------------------------------------------------------------
# Group Orders (Shared Link Where Friends Add Items Live)
# ---------------------------------------------------------------------------

def create_group_order(db: Session, host: User, restaurant_id: str | None = None, title: str = "Group Feast") -> dict:
    """
    Creates a shareable group-order room hosted by `host`.
    If the host already has items in their cart for that restaurant, those items
    are automatically copied into the shared room.
    """
    cart = view_cart(db, host)
    target_rest_id = str(restaurant_id or cart.get("restaurant_id") or "").strip()
    rest = db.query(Restaurant).filter(Restaurant.id == target_rest_id).first() if target_rest_id else None
    if not rest:
        rest = db.query(Restaurant).filter(Restaurant.city == host.city, Restaurant.is_open.is_(True)).first()
    if not rest:
        return {"ok": False, "error": "No open restaurant available for this group order."}
    if not rest.is_open:
        return {"ok": False, "error": f'"{rest.name}" is currently closed and cannot accept group orders.'}

    group_id = f"GRP-{secrets.token_hex(3).upper()}"
    group = GroupOrder(
        id=group_id,
        host_user_id=host.id,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        title=str(title or "Group Feast").strip()[:120],
        status="OPEN",
    )
    db.add(group)
    db.flush()

    # Copy host's current cart items if they belong to the same restaurant
    if cart["restaurant_id"] == rest.id:
        for i in cart["items"]:
            db.add(GroupOrderItem(
                group_id=group.id,
                member_name=host.display_name,
                dish_id=i["dish_id"],
                dish_name=i["name"],
                price=i["price"],
                quantity=i["quantity"],
                veg_type=i["veg_type"],
            ))

    db.commit()
    db.refresh(group)
    return {"ok": True, "group": group.to_dict()}


def get_group_order_with_menu(db: Session, group_id: str) -> dict:
    """
    Public read for a shared group link (`?group=GRP-XXXXXX`).
    Returns the group room, every friend's items, per-person split, and safe menu.
    """
    group = (
        db.query(GroupOrder)
        .options(selectinload(GroupOrder.items), selectinload(GroupOrder.host))
        .filter(GroupOrder.id == str(group_id or "").strip().upper())
        .first()
    )
    if not group:
        return {"ok": False, "error": f'Group order "{group_id}" not found.'}

    rest = db.query(Restaurant).options(selectinload(Restaurant.dishes)).filter(Restaurant.id == group.restaurant_id).first()
    clean_desc = guardrails.sanitize_restaurant_description(rest.description if rest else "")
    menu = [d.to_dict() for d in sorted(rest.dishes, key=lambda x: x.id)] if rest else []

    return {
        "ok": True,
        "group": group.to_dict(),
        "restaurant": {
            "id": rest.id if rest else group.restaurant_id,
            "name": rest.name if rest else group.restaurant_name,
            "city": rest.city if rest else "",
            "cuisine": rest.cuisine if rest else "",
            "rating": rest.rating if rest else 4.0,
            "is_open": rest.is_open if rest else False,
            "description": clean_desc["sanitized"],
        },
        "menu": menu,
    }


def add_group_order_item(db: Session, group_id: str, member_name: str, dish_id: str, quantity: int = 1) -> dict:
    """Adds a friend's dish to an OPEN group order and broadcasts live via SSE."""
    group = (
        db.query(GroupOrder)
        .options(selectinload(GroupOrder.items), selectinload(GroupOrder.host))
        .filter(GroupOrder.id == str(group_id or "").strip().upper())
        .first()
    )
    if not group:
        return {"ok": False, "error": f'Group order "{group_id}" not found.'}
    if group.status != "OPEN":
        return {"ok": False, "error": f"This group order is already {group.status}."}

    name = str(member_name or "").strip()[:80]
    if not name:
        return {"ok": False, "error": "Please enter your name before adding an item."}

    qty = max(1, min(20, int(quantity or 1)))
    dish = db.query(Dish).filter(Dish.id == str(dish_id or "").strip(), Dish.restaurant_id == group.restaurant_id).first()
    if not dish:
        return {"ok": False, "error": f'Dish "{dish_id}" is not on {group.restaurant_name}\'s menu.'}

    existing = (
        db.query(GroupOrderItem)
        .filter(GroupOrderItem.group_id == group.id, GroupOrderItem.member_name == name, GroupOrderItem.dish_id == dish.id)
        .first()
    )
    if existing:
        existing.quantity = min(30, existing.quantity + qty)
    else:
        db.add(GroupOrderItem(
            group_id=group.id,
            member_name=name,
            dish_id=dish.id,
            dish_name=dish.name,
            price=dish.price,
            quantity=qty,
            veg_type=dish.veg_type,
        ))
    db.commit()
    db.refresh(group)
    dto = group.to_dict()
    simulator.broadcast_group(dto)
    return {"ok": True, "group": dto}


def remove_group_order_item(db: Session, group_id: str, item_id: int) -> dict:
    """Removes a single line item from an OPEN group order and broadcasts live."""
    group = (
        db.query(GroupOrder)
        .options(selectinload(GroupOrder.items), selectinload(GroupOrder.host))
        .filter(GroupOrder.id == str(group_id or "").strip().upper())
        .first()
    )
    if not group:
        return {"ok": False, "error": "Group order not found."}
    if group.status != "OPEN":
        return {"ok": False, "error": f"Cannot edit a {group.status} group order."}

    db.query(GroupOrderItem).filter(GroupOrderItem.id == item_id, GroupOrderItem.group_id == group.id).delete()
    db.commit()
    db.refresh(group)
    dto = group.to_dict()
    simulator.broadcast_group(dto)
    return {"ok": True, "group": dto}


def place_group_order(db: Session, host: User, group_id: str, high_value_confirmed: bool = False) -> dict:
    """
    Host-only: finalizes a shared group order into a real tracked Twiggy Order.
    Respects the ₹2,000 high-value confirmation gate (M5) and broadcasts live.
    """
    group = (
        db.query(GroupOrder)
        .options(selectinload(GroupOrder.items), selectinload(GroupOrder.host))
        .filter(GroupOrder.id == str(group_id or "").strip().upper())
        .first()
    )
    if not group:
        return {"ok": False, "error": "Group order not found."}
    if group.host_user_id != host.id:
        return {"ok": False, "error": "Only the group host can place the final order."}
    if group.status != "OPEN":
        return {"ok": False, "error": f"Group order is already {group.status}."}
    if not group.items:
        return {"ok": False, "error": "No items in the group order yet."}

    rest = db.query(Restaurant).filter(Restaurant.id == group.restaurant_id).first()
    if not rest or not rest.is_open:
        return {"ok": False, "error": f'"{group.restaurant_name}" is closed and cannot accept orders.'}

    group_dto = group.to_dict()
    hv = guardrails.validate_high_value_order(group_dto["total"], bool(high_value_confirmed))
    if not hv["ok"]:
        return {
            "ok": False,
            "code": "HIGH_VALUE_CONFIRMATION_REQUIRED",
            "requires_high_value_confirmation": True,
            "total": group_dto["total"],
            "error": hv["reason"],
        }

    # Aggregate identical dishes across friends into the final OrderItem rows
    merged: dict[str, dict] = {}
    for gi in group.items:
        entry = merged.setdefault(gi.dish_id, {
            "dish_id": gi.dish_id,
            "name": gi.dish_name,
            "price": gi.price,
            "quantity": 0,
            "veg_type": gi.veg_type,
        })
        entry["quantity"] += gi.quantity

    now = utcnow()
    order = Order(
        id=_next_order_id(db),
        user_id=host.id,
        restaurant_id=rest.id,
        restaurant_name=rest.name,
        subtotal=group_dto["subtotal"],
        delivery_fee=group_dto["delivery_fee"],
        gst=group_dto["gst"],
        total=group_dto["total"],
        eta_minutes=compute_eta(20, rest, host)["eta_minutes"],
        delivery_address=host.address,
        status="PLACED",
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    db.flush()

    for m in merged.values():
        dish = db.query(Dish).filter(Dish.id == m["dish_id"]).first()
        db.add(OrderItem(
            order_id=order.id,
            dish_id=m["dish_id"],
            restaurant_id=rest.id,
            restaurant_name=rest.name,
            name=m["name"],
            price=m["price"],
            quantity=m["quantity"],
            veg_type=m["veg_type"],
            jain_friendly=bool(dish.jain_friendly) if dish else False,
            spice_level=int(dish.spice_level) if dish else 2,
            allergens=(dish.allergens or []) if dish else [],
        ))

    db.add(OrderStatusHistory(
        order_id=order.id,
        status="PLACED",
        note=f"Group order {group.id} placed ({len(group_dto['per_member_subtotal'])} member(s)).",
        timestamp=now,
    ))
    group.status = "PLACED"
    group.placed_order_id = order.id
    db.commit()
    db.refresh(order)
    db.refresh(group)

    order_dict = order.to_dict()
    simulator.start_order_simulation(order.id)
    simulator.broadcast_order(order_dict)
    simulator.broadcast_group(group.to_dict())
    return {"ok": True, "order": order_dict, "group": group.to_dict()}
