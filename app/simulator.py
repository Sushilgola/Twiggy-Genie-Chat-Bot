
"""
Order-status lifecycle simulator with pub/sub queues for SSE live tracking (M2 + G3).

Every newly placed order advances automatically through:
  PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
using a lightweight daemon thread and broadcasts snapshots to active SSE clients.
"""
import queue
import threading
from .config import ORDER_STEP_SECONDS
from .database import SessionLocal
from .models import Order, OrderStatusHistory, utcnow

ORDER_STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE_STATUSES = {"PLACED", "ACCEPTED", "PREPARING"}

_lock = threading.Lock()
_stop_events: dict[str, threading.Event] = {}
_subscribers: dict[str, list[queue.Queue]] = {}
_group_subscribers: dict[str, list[queue.Queue]] = {}


def subscribe_group(group_id: str) -> queue.Queue:
    """Registers a queue to receive real-time updates for a shared GroupOrder."""
    q: queue.Queue = queue.Queue()
    with _lock:
        _group_subscribers.setdefault(group_id, []).append(q)
    return q


def unsubscribe_group(group_id: str, q: queue.Queue) -> None:
    """Removes a group subscriber queue when a client disconnects."""
    with _lock:
        listeners = _group_subscribers.get(group_id, [])
        if q in listeners:
            listeners.remove(q)


def broadcast_group(group_dict: dict) -> None:
    """Pushes the latest GroupOrder snapshot to every host/friend listening via SSE."""
    group_id = group_dict.get("id")
    if not group_id:
        return
    with _lock:
        listeners = list(_group_subscribers.get(group_id, []))
    for q in listeners:
        q.put(group_dict)


def status_note(status: str) -> str:
    """Returns a friendly human-readable note for each lifecycle stage."""
    notes = {
        "PLACED": "Order placed.",
        "ACCEPTED": "Restaurant accepted your order.",
        "PREPARING": "Chef is freshly preparing your dishes.",
        "OUT_FOR_DELIVERY": "Delivery partner picked up your order and is on the way.",
        "DELIVERED": "Order delivered. Enjoy your meal!",
        "CANCELLED": "Order cancelled by user.",
    }
    return notes.get(status, "Status updated.")


def subscribe(order_id: str) -> queue.Queue:
    """Registers a thread-safe queue to receive real-time snapshots for one order."""
    q: queue.Queue = queue.Queue()
    with _lock:
        _subscribers.setdefault(order_id, []).append(q)
    return q


def unsubscribe(order_id: str, q: queue.Queue) -> None:
    """Unregisters a subscriber queue when an SSE client disconnects."""
    with _lock:
        listeners = _subscribers.get(order_id, [])
        if q in listeners:
            listeners.remove(q)


def broadcast_order(order_dict: dict) -> None:
    """Pushes the latest order snapshot to all SSE subscribers listening to it."""
    order_id = order_dict.get("id")
    if not order_id:
        return
    with _lock:
        listeners = list(_subscribers.get(order_id, []))
    for q in listeners:
        q.put(order_dict)


def stop_order_simulation(order_id: str) -> None:
    """Stops a running simulation thread (e.g. when an order is cancelled)."""
    with _lock:
        ev = _stop_events.pop(order_id, None)
    if ev:
        ev.set()


def start_order_simulation(order_id: str) -> None:
    """Starts a background daemon thread advancing an order through its lifecycle."""
    stop_order_simulation(order_id)
    stop_event = threading.Event()
    with _lock:
        _stop_events[order_id] = stop_event

    def _run():
        step_sec = max(1, ORDER_STEP_SECONDS)
        for next_status in ORDER_STATUSES[1:]:
            if stop_event.wait(step_sec):
                break
            db = SessionLocal()
            try:
                order = db.query(Order).filter(Order.id == order_id).first()
                if not order or order.status in ("CANCELLED", "DELIVERED"):
                    break
                now = utcnow()
                order.status = next_status
                order.updated_at = now
                db.add(OrderStatusHistory(
                    order_id=order.id,
                    status=next_status,
                    note=status_note(next_status),
                    timestamp=now,
                ))
                db.commit()
                db.refresh(order)
                broadcast_order(order.to_dict())
            except Exception as exc:
                print(f"[Simulator] Error updating order {order_id}: {exc}")
                db.rollback()
                break
            finally:
                db.close()
        with _lock:
            _stop_events.pop(order_id, None)

    threading.Thread(target=_run, name=f"order-sim-{order_id}", daemon=True).start()
