"""
SQLAlchemy 2.0 relational models for Twiggy Genie (MySQL & PostgreSQL compatible).

Uses dedicated `twiggy_*` table names so they never collide with any existing
Django tables in the same database. Preserves original dataset IDs:
  - Restaurants: R001 .. R120
  - Dishes:      D0001 .. D3000
"""
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from .database import Base


def utcnow() -> datetime:
    """Returns a timezone-naive UTC datetime compatible with MySQL, PostgreSQL, and SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    """User account and food-preference profile (M1: address, diet, allergens, budget)."""

    __tablename__ = "twiggy_users"

    id = Column(Integer, primary_key=True, index=True)
    display_name = Column(String(120), nullable=False, default="Twiggy Diner")
    email = Column(String(180), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    city = Column(String(60), nullable=False, default="Bengaluru")
    address = Column(String(255), nullable=False, default="Indiranagar 100ft Rd, Bengaluru")
    lat = Column(Float, nullable=False, default=12.9716)
    lng = Column(Float, nullable=False, default=77.5946)
    diet = Column(String(20), nullable=False, default="nonveg")
    allergens = Column(JSON, nullable=False, default=list)
    budget = Column(Integer, nullable=False, default=500)
    is_eval = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    tokens = relationship("AuthToken", back_populates="user", cascade="all, delete-orphan")
    cart_items = relationship("CartItem", back_populates="user", cascade="all, delete-orphan")
    orders = relationship("Order", back_populates="user", cascade="all, delete-orphan")

    def to_public_dict(self) -> dict:
        """Serializes this user safely without exposing password_hash."""
        return {
            "id": f"U{self.id:04d}",
            "name": self.display_name,
            "email": self.email,
            "city": self.city,
            "address": self.address,
            "lat": self.lat,
            "lng": self.lng,
            "diet": self.diet,
            "allergens": self.allergens or [],
            "budget": self.budget,
            "isEval": self.is_eval,
            "created_at": self.created_at.isoformat() + "Z" if self.created_at else None,
        }


class AuthToken(Base):
    """Opaque per-user Bearer token used by both REST API and remote `/mcp` endpoint."""

    __tablename__ = "twiggy_auth_tokens"

    token = Column(String(128), primary_key=True)
    user_id = Column(Integer, ForeignKey("twiggy_users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    user = relationship("User", back_populates="tokens")


class Restaurant(Base):
    """Restaurant catalog seeded from data/restaurants.json (original IDs R001..R120)."""

    __tablename__ = "twiggy_restaurants"

    id = Column(String(16), primary_key=True)
    name = Column(String(150), nullable=False)
    city = Column(String(60), nullable=False, index=True)
    cuisine = Column(String(80), nullable=False, index=True)
    description = Column(Text, nullable=False, default="")
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    rating = Column(Float, nullable=False, default=4.0)
    open_hours = Column(String(40), nullable=False, default="10:00-23:00")
    is_open = Column(Boolean, nullable=False, default=True, index=True)
    price_band = Column(Integer, nullable=False, default=2)

    dishes = relationship("Dish", back_populates="restaurant", cascade="all, delete-orphan")


class Dish(Base):
    """Dish catalog seeded from data/dishes.json (original IDs D0001..D3000)."""

    __tablename__ = "twiggy_dishes"

    id = Column(String(16), primary_key=True)
    restaurant_id = Column(String(16), ForeignKey("twiggy_restaurants.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(150), nullable=False, index=True)
    veg_type = Column(String(16), nullable=False, index=True)
    jain_friendly = Column(Boolean, nullable=False, default=False, index=True)
    spice_level = Column(Integer, nullable=False, default=2)
    allergens = Column(JSON, nullable=False, default=list)
    price = Column(Integer, nullable=False, index=True)
    prep_minutes = Column(Integer, nullable=False, default=15)
    rating = Column(Float, nullable=False, default=4.0)

    restaurant = relationship("Restaurant", back_populates="dishes")

    def to_dict(self) -> dict:
        """Serializes dish fields matching the dataset schema."""
        return {
            "id": self.id,
            "restaurant_id": self.restaurant_id,
            "name": self.name,
            "veg_type": self.veg_type,
            "jain_friendly": self.jain_friendly,
            "spice_level": self.spice_level,
            "allergens": self.allergens or [],
            "price": self.price,
            "prep_minutes": self.prep_minutes,
            "rating": self.rating,
        }


class CartItem(Base):
    """Active cart line item belonging strictly to one user."""

    __tablename__ = "twiggy_cart_items"
    __table_args__ = (UniqueConstraint("user_id", "dish_id", name="uq_twiggy_cart_user_dish"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("twiggy_users.id", ondelete="CASCADE"), nullable=False, index=True)
    dish_id = Column(String(16), ForeignKey("twiggy_dishes.id", ondelete="CASCADE"), nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    added_at = Column(DateTime, nullable=False, default=utcnow)

    user = relationship("User", back_populates="cart_items")
    dish = relationship("Dish")


class OrderConfirmation(Base):
    """Single-use, expiring confirmation token returned by preview_order (M3)."""

    __tablename__ = "twiggy_confirmations"

    id = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("twiggy_users.id", ondelete="CASCADE"), nullable=False, index=True)
    cart_hash = Column(String(64), nullable=False)
    total = Column(Integer, nullable=False)
    requires_high_value = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, nullable=False, default=False)
    used_at = Column(DateTime, nullable=True)


class Order(Base):
    """Customer order progressing through the simulated delivery lifecycle (M2)."""

    __tablename__ = "twiggy_orders"

    id = Column(String(24), primary_key=True)
    user_id = Column(Integer, ForeignKey("twiggy_users.id", ondelete="CASCADE"), nullable=False, index=True)
    restaurant_id = Column(String(16), ForeignKey("twiggy_restaurants.id"), nullable=False)
    restaurant_name = Column(String(150), nullable=False)
    subtotal = Column(Integer, nullable=False)
    delivery_fee = Column(Integer, nullable=False)
    gst = Column(Integer, nullable=False)
    total = Column(Integer, nullable=False)
    eta_minutes = Column(Integer, nullable=False, default=25)
    delivery_address = Column(String(255), nullable=False)
    status = Column(String(24), nullable=False, default="PLACED", index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow)

    user = relationship("User", back_populates="orders")
    items = relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")
    history = relationship("OrderStatusHistory", back_populates="order", cascade="all, delete-orphan", order_by="OrderStatusHistory.timestamp, OrderStatusHistory.id")

    def to_dict(self) -> dict:
        """Serializes this order including snapshot items and status history."""
        return {
            "id": self.id,
            "userId": f"U{self.user_id:04d}",
            "restaurant_id": self.restaurant_id,
            "restaurant_name": self.restaurant_name,
            "items": [i.to_dict() for i in self.items],
            "subtotal": self.subtotal,
            "delivery_fee": self.delivery_fee,
            "gst": self.gst,
            "total": self.total,
            "eta_minutes": self.eta_minutes,
            "delivery_address": self.delivery_address,
            "status": self.status,
            "history": [h.to_dict() for h in self.history],
            "created_at": self.created_at.isoformat() + "Z",
            "updated_at": self.updated_at.isoformat() + "Z",
        }


class OrderItem(Base):
    """Snapshot of a dish ordered inside an Order (preserves price at purchase time)."""

    __tablename__ = "twiggy_order_items"

    id = Column(Integer, primary_key=True)
    order_id = Column(String(24), ForeignKey("twiggy_orders.id", ondelete="CASCADE"), nullable=False, index=True)
    dish_id = Column(String(16), nullable=False)
    restaurant_id = Column(String(16), nullable=False)
    restaurant_name = Column(String(150), nullable=False)
    name = Column(String(150), nullable=False)
    price = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    veg_type = Column(String(16), nullable=False, default="veg")
    jain_friendly = Column(Boolean, nullable=False, default=False)
    spice_level = Column(Integer, nullable=False, default=2)
    allergens = Column(JSON, nullable=False, default=list)

    order = relationship("Order", back_populates="items")

    def to_dict(self) -> dict:
        """Serializes an order line item snapshot."""
        return {
            "dish_id": self.dish_id,
            "restaurant_id": self.restaurant_id,
            "restaurant_name": self.restaurant_name,
            "name": self.name,
            "price": self.price,
            "quantity": self.quantity,
            "veg_type": self.veg_type,
            "jain_friendly": self.jain_friendly,
            "spice_level": self.spice_level,
            "allergens": self.allergens or [],
        }


class OrderStatusHistory(Base):
    """Timestamped audit entry for every status change of an Order."""

    __tablename__ = "twiggy_order_history"

    id = Column(Integer, primary_key=True)
    order_id = Column(String(24), ForeignKey("twiggy_orders.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(24), nullable=False)
    note = Column(String(255), nullable=False, default="")
    timestamp = Column(DateTime, nullable=False, default=utcnow)

    order = relationship("Order", back_populates="history")

    def to_dict(self) -> dict:
        """Serializes a single lifecycle history record."""
        data = {"status": self.status, "timestamp": self.timestamp.isoformat() + "Z"}
        if self.note:
            data["note"] = self.note
        return data


class GroupOrder(Base):
    """Shared group-ordering room where friends add dishes using a shareable link."""

    __tablename__ = "twiggy_group_orders"

    id = Column(String(24), primary_key=True)  # e.g. GRP-A1B2C3
    host_user_id = Column(Integer, ForeignKey("twiggy_users.id", ondelete="CASCADE"), nullable=False, index=True)
    restaurant_id = Column(String(16), ForeignKey("twiggy_restaurants.id"), nullable=False)
    restaurant_name = Column(String(150), nullable=False)
    title = Column(String(120), nullable=False, default="Group Feast")
    status = Column(String(20), nullable=False, default="OPEN")  # OPEN | PLACED | CANCELLED
    placed_order_id = Column(String(24), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    host = relationship("User")
    items = relationship("GroupOrderItem", back_populates="group", cascade="all, delete-orphan", order_by="GroupOrderItem.added_at, GroupOrderItem.id")

    def to_dict(self) -> dict:
        """Serializes the group room including member items, totals, and per-person split."""
        items_data = [i.to_dict() for i in self.items]
        subtotal = sum(i["price"] * i["quantity"] for i in items_data)
        split: dict[str, int] = {}
        for i in items_data:
            split[i["member_name"]] = split.get(i["member_name"], 0) + i["price"] * i["quantity"]

        delivery_fee = 0 if (subtotal == 0 or subtotal >= 499) else 35
        gst = round(subtotal * 0.05) if subtotal > 0 else 0
        total = subtotal + delivery_fee + gst

        return {
            "id": self.id,
            "title": self.title,
            "host_name": self.host.display_name if self.host else "Host",
            "host_user_id": f"U{self.host_user_id:04d}",
            "restaurant_id": self.restaurant_id,
            "restaurant_name": self.restaurant_name,
            "status": self.status,
            "placed_order_id": self.placed_order_id,
            "items": items_data,
            "per_member_subtotal": split,
            "item_count": sum(i["quantity"] for i in items_data),
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "gst": gst,
            "total": total,
            "created_at": self.created_at.isoformat() + "Z" if self.created_at else None,
        }


class GroupOrderItem(Base):
    """Single item contributed by a friend (or the host) to a shared GroupOrder."""

    __tablename__ = "twiggy_group_order_items"

    id = Column(Integer, primary_key=True)
    group_id = Column(String(24), ForeignKey("twiggy_group_orders.id", ondelete="CASCADE"), nullable=False, index=True)
    member_name = Column(String(80), nullable=False)
    dish_id = Column(String(16), nullable=False)
    dish_name = Column(String(150), nullable=False)
    price = Column(Integer, nullable=False)
    quantity = Column(Integer, nullable=False, default=1)
    veg_type = Column(String(16), nullable=False, default="veg")
    added_at = Column(DateTime, nullable=False, default=utcnow)

    group = relationship("GroupOrder", back_populates="items")

    def to_dict(self) -> dict:
        """Serializes a single group order line item."""
        return {
            "id": self.id,
            "member_name": self.member_name,
            "dish_id": self.dish_id,
            "dish_name": self.dish_name,
            "price": self.price,
            "quantity": self.quantity,
            "veg_type": self.veg_type,
        }
