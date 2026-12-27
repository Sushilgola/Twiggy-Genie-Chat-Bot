"""
Idempotent database seeding for Twiggy Genie (FastAPI + SQLAlchemy).

Loads 120 restaurants (`R001`..`R120`), 3,000 dishes (`D0001`..`D3000`), and
a friendly demo account (`demo@twiggy.in` / `password123`) with one past
delivered order so Preference Memory (G2) works immediately out of the box.

Works identically on MySQL, PostgreSQL, and SQLite with zero dialect hacks.
Runs automatically on FastAPI startup if the database is empty, or manually:
  python -m app.seed
"""
import json
from datetime import timedelta
from sqlalchemy.orm import Session
from .config import DISHES_FILE, RESTAURANTS_FILE
from .database import SessionLocal, init_db
from .models import Dish, Order, OrderItem, OrderStatusHistory, Restaurant, User, utcnow
from .security import hash_password


def seed_database(db: Session, force: bool = False) -> dict:
    """Seeds restaurants, dishes, and demo user if missing (or upserts when force=True)."""
    existing_rest = db.query(Restaurant).count()
    existing_dish = db.query(Dish).count()

    if force or existing_rest == 0 or existing_dish == 0:
        with open(RESTAURANTS_FILE, "r", encoding="utf-8") as f:
            restaurants_data = json.load(f)
        with open(DISHES_FILE, "r", encoding="utf-8") as f:
            dishes_data = json.load(f)

        existing_r_ids = {r[0] for r in db.query(Restaurant.id).all()}
        for r in restaurants_data:
            if r["id"] not in existing_r_ids or force:
                db.merge(Restaurant(
                    id=r["id"],
                    name=r["name"],
                    city=r["city"],
                    cuisine=r["cuisine"],
                    description=r.get("description", ""),
                    lat=r["lat"],
                    lng=r["lng"],
                    rating=r["rating"],
                    open_hours=r.get("open_hours", "10:00-23:00"),
                    is_open=bool(r.get("is_open", True)),
                    price_band=int(r.get("price_band", 2)),
                ))
        db.commit()

        existing_d_ids = {d[0] for d in db.query(Dish.id).all()}
        to_add = []
        for d in dishes_data:
            obj = Dish(
                id=d["id"],
                restaurant_id=d["restaurant_id"],
                name=d["name"],
                veg_type=d["veg_type"],
                jain_friendly=bool(d.get("jain_friendly", False)),
                spice_level=int(d.get("spice_level", 2)),
                allergens=d.get("allergens", []),
                price=int(d["price"]),
                prep_minutes=int(d.get("prep_minutes", 15)),
                rating=float(d.get("rating", 4.0)),
            )
            if force:
                db.merge(obj)
            elif d["id"] not in existing_d_ids:
                to_add.append(obj)
        if to_add:
            db.bulk_save_objects(to_add)
        db.commit()

    # Seed friendly demo account + 1 historical delivered order for Preference Memory (G2)
    demo = db.query(User).filter(User.email == "demo@twiggy.in").first()
    if not demo:
        demo = User(
            display_name="Aarav Sharma",
            email="demo@twiggy.in",
            password_hash=hash_password("password123"),
            city="Bengaluru",
            address="Indiranagar 100ft Rd, Bengaluru",
            lat=12.9716,
            lng=77.5946,
            diet="veg",
            allergens=["peanut"],
            budget=500,
        )
        db.add(demo)
        db.commit()
        db.refresh(demo)

    if db.query(Order).filter(Order.user_id == demo.id).count() == 0:
        sample_rest = db.query(Restaurant).filter(Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True)).first()
        if sample_rest:
            sample_dish = next(
                (
                    d
                    for d in db.query(Dish).filter(Dish.restaurant_id == sample_rest.id, Dish.veg_type == "veg").all()
                    if "peanut" not in (d.allergens or [])
                ),
                None,
            )
            if sample_dish:
                gst = round(sample_dish.price * 0.05)
                now = utcnow()
                order = Order(
                    id="ORD-0001",
                    user_id=demo.id,
                    restaurant_id=sample_rest.id,
                    restaurant_name=sample_rest.name,
                    subtotal=sample_dish.price,
                    delivery_fee=35,
                    gst=gst,
                    total=sample_dish.price + 35 + gst,
                    eta_minutes=sample_dish.prep_minutes + 10,
                    delivery_address=demo.address,
                    status="DELIVERED",
                    created_at=now - timedelta(days=1),
                    updated_at=now - timedelta(hours=23),
                )
                db.add(order)
                db.flush()
                db.add(OrderItem(
                    order_id=order.id,
                    dish_id=sample_dish.id,
                    restaurant_id=sample_rest.id,
                    restaurant_name=sample_rest.name,
                    name=sample_dish.name,
                    price=sample_dish.price,
                    quantity=1,
                    veg_type=sample_dish.veg_type,
                    jain_friendly=sample_dish.jain_friendly,
                    spice_level=sample_dish.spice_level,
                    allergens=sample_dish.allergens or [],
                ))
                db.add(OrderStatusHistory(order_id=order.id, status="PLACED", timestamp=now - timedelta(days=1)))
                db.add(OrderStatusHistory(
                    order_id=order.id,
                    status="DELIVERED",
                    note="Order delivered. Enjoy your meal!",
                    timestamp=now - timedelta(hours=23),
                ))
                db.commit()

    return {
        "restaurants": db.query(Restaurant).count(),
        "dishes": db.query(Dish).count(),
        "users": db.query(User).count(),
    }


if __name__ == "__main__":
    init_db()
    session = SessionLocal()
    try:
        counts = seed_database(session, force=True)
        print(f"Seeded {counts['restaurants']} restaurants, {counts['dishes']} dishes, {counts['users']} users.")
    finally:
        session.close()
