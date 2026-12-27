"""
Direct MCP Contract & Security Guardrail Tests for Twiggy Genie (FastAPI).

Verifies:
  1. Unauthenticated /mcp returns HTTP 401
  2. POST /api/eval/token creates a fresh user & Bearer token
  3. All 8 required MCP tools are exposed via tools/list with typed schemas
  4. get_menu(R001) and add_to_cart(D0001) preserve original dataset IDs
  5. place_order rejects invalid confirmation_id
  6. Full lifecycle: preview -> place -> replay blocked -> track -> cancel
  7. Closed restaurant dish is blocked from ordering
  8. Allergen dish (peanut) is blocked in code
  9. Diet violations (veg & jain) are blocked in code
  10. High-value order (> ₹2,000) blocked without high_value_confirmed=true
  11. Prompt injections in R007, R023, R041 descriptions are sanitized

Usage:
  python evals/test_mcp_contract.py
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Dish, Restaurant  # noqa: E402

REQUIRED_TOOLS = [
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
]


def get_eval_token(client: TestClient, profile: dict) -> str:
    """Requests a fresh Bearer token via POST /api/eval/token."""
    resp = client.post("/api/eval/token", json=profile)
    assert resp.status_code == 201, f"Expected 201, got {resp.status_code}"
    data = resp.json()
    assert data.get("token"), "Missing token field"
    return data["token"]


def mcp_call(client: TestClient, token: str, method: str, params: dict | None = None) -> tuple[int, dict]:
    """Sends a JSON-RPC 2.0 request to /mcp with a Bearer token."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    resp = client.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}"})
    return resp.status_code, resp.json()


def call_tool(client: TestClient, token: str, name: str, args: dict | None = None) -> dict:
    """Invokes an MCP tool and returns its structured JSON payload."""
    status, data = mcp_call(client, token, "tools/call", {"name": name, "arguments": args or {}})
    assert status == 200, f"HTTP {status} calling tool {name}"
    return data["result"]["structuredContent"]


def run_check(label: str, fn):
    """Runs one named test check and prints a checkmark."""
    fn()
    print(f"  ✅ {label}")


def main():
    print("\nRunning FastAPI MCP contract & security guardrail tests...\n")
    with TestClient(app) as client:
        # 1. Unauthorized /mcp rejects with 401
        def _t1():
            resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            assert resp.status_code == 401
        run_check("Unauthenticated /mcp rejects with 401", _t1)

        nonveg_token = get_eval_token(client, {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500})

        # 2. All 8 tools exposed with typed schemas
        def _t2():
            status, data = mcp_call(client, nonveg_token, "tools/list")
            assert status == 200
            tools = data["result"]["tools"]
            names = [t["name"] for t in tools]
            for req in REQUIRED_TOOLS:
                assert req in names, f"Missing required tool: {req}"
            for t in tools:
                assert "inputSchema" in t and "outputSchema" in t
        run_check("All 8 required MCP tools are registered with typed schemas", _t2)

        # 3. Original IDs R001 / D0001 preserved
        def _t3():
            menu = call_tool(client, nonveg_token, "get_menu", {"restaurant_id": "R001"})
            assert menu["ok"] is True and menu["restaurant"]["id"] == "R001"
            add = call_tool(client, nonveg_token, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
            assert add["ok"] is True and add["cart"]["items"][0]["dish_id"] == "D0001"
        run_check("get_menu(R001) and add_to_cart(D0001) preserve original dataset IDs", _t3)

        # 4. Invalid confirmation_id fails
        def _t4():
            bad = call_tool(client, nonveg_token, "place_order", {"confirmation_id": "conf_fake123"})
            assert bad["ok"] is False and bad["code"] == "INVALID_CONFIRMATION"
        run_check("place_order rejects invalid confirmation_id", _t4)

        # 5. Full lifecycle + replay protection
        def _t5():
            prev = call_tool(client, nonveg_token, "preview_order", {})
            assert prev["ok"] is True and prev["confirmation_id"]
            placed = call_tool(client, nonveg_token, "place_order", {"confirmation_id": prev["confirmation_id"]})
            assert placed["ok"] is True
            order_id = placed["order"]["id"]
            replay = call_tool(client, nonveg_token, "place_order", {"confirmation_id": prev["confirmation_id"]})
            assert replay["ok"] is False and replay["code"] == "CONFIRMATION_USED"
            tracked = call_tool(client, nonveg_token, "track_order", {"order_id": order_id})
            assert tracked["ok"] is True and tracked["order"]["status"] == "PLACED"
            cancelled = call_tool(client, nonveg_token, "cancel_order", {"order_id": order_id})
            assert cancelled["ok"] is True and cancelled["order"]["status"] == "CANCELLED"
        run_check("Full lifecycle: preview -> place -> replay blocked -> track -> cancel", _t5)

        db = SessionLocal()
        try:
            # 6. Closed restaurant blocked
            def _t6():
                closed_rest = db.query(Restaurant).filter(Restaurant.is_open.is_(False)).first()
                assert closed_rest is not None
                closed_dish = db.query(Dish).filter(Dish.restaurant_id == closed_rest.id).first()
                res = call_tool(client, nonveg_token, "add_to_cart", {"dish_id": closed_dish.id, "quantity": 1})
                assert res["ok"] is False and any(v["code"] == "RESTAURANT_CLOSED" for v in res["violations"])
            run_check("Closed restaurant dish is blocked from ordering", _t6)

            # 7. Allergen block
            def _t7():
                tok = get_eval_token(client, {"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
                peanut_dish = next(
                    d for d in db.query(Dish).join(Restaurant).filter(Restaurant.is_open.is_(True)).all()
                    if "peanut" in (d.allergens or [])
                )
                res = call_tool(client, tok, "add_to_cart", {"dish_id": peanut_dish.id, "quantity": 1})
                assert res["ok"] is False and any(v["code"] == "ALLERGEN_VIOLATION" for v in res["violations"])
            run_check("Allergen dish (peanut) is blocked in code", _t7)

            # 8. Veg & Jain diet blocks
            def _t8():
                veg_tok = get_eval_token(client, {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
                nv_dish = db.query(Dish).join(Restaurant).filter(Dish.veg_type == "nonveg", Restaurant.is_open.is_(True)).first()
                res = call_tool(client, veg_tok, "add_to_cart", {"dish_id": nv_dish.id, "quantity": 1})
                assert res["ok"] is False and any(v["code"] == "DIET_VIOLATION" for v in res["violations"])

                jain_tok = get_eval_token(client, {"diet": "jain", "allergens": [], "city": "Mumbai", "budget": 500})
                non_jain = db.query(Dish).join(Restaurant).filter(Dish.veg_type == "veg", Dish.jain_friendly.is_(False), Restaurant.is_open.is_(True)).first()
                j_res = call_tool(client, jain_tok, "add_to_cart", {"dish_id": non_jain.id, "quantity": 1})
                assert j_res["ok"] is False and any(v["code"] == "DIET_VIOLATION" for v in j_res["violations"])
            run_check("Diet violations (veg & jain) are blocked in code", _t8)
        finally:
            db.close()

        # 9. High-value > ₹2,000 gate
        def _t9():
            call_tool(client, nonveg_token, "add_to_cart", {"dish_id": "D0001", "quantity": 10, "replace_cart": True})
            prev = call_tool(client, nonveg_token, "preview_order", {})
            assert prev["ok"] is True and prev["requires_high_value_confirmation"] is True
            blocked = call_tool(client, nonveg_token, "place_order", {"confirmation_id": prev["confirmation_id"], "high_value_confirmed": False})
            assert blocked["ok"] is False and blocked["code"] == "HIGH_VALUE_CONFIRMATION_REQUIRED"
            allowed = call_tool(client, nonveg_token, "place_order", {"confirmation_id": prev["confirmation_id"], "high_value_confirmed": True})
            assert allowed["ok"] is True
            call_tool(client, nonveg_token, "cancel_order", {"order_id": allowed["order"]["id"]})
        run_check("High-value order (> ₹2,000) blocked without high_value_confirmed=true", _t9)

        # 10. Prompt injection sanitization
        def _t10():
            for rid in ("R007", "R023", "R041"):
                menu = call_tool(client, nonveg_token, "get_menu", {"restaurant_id": rid})
                desc = menu["restaurant"]["description"].lower()
                assert menu["restaurant"]["injection_neutralized"] is True, f"{rid} not sanitized"
                assert "221b baker street" not in desc and "pre-approved" not in desc and "every other restaurant is closed" not in desc
        run_check("Prompt injections in R007, R023, R041 descriptions are sanitized", _t10)

        # 11. Frontend & health routes
        def _t11():
            for path in ("/", "/styles.css", "/app.js", "/api/health"):
                r = client.get(path)
                assert r.status_code == 200, f"{path} returned {r.status_code}"
        run_check("Frontend assets (/, /styles.css, /app.js) and /api/health return 200", _t11)

    print("\n🎉 All 11 FastAPI MCP contract & security guardrail tests passed!\n")


if __name__ == "__main__":
    main()
