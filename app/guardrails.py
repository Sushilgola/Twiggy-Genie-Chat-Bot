"""
Code-level safety and security guardrails for Twiggy Genie (Requirement M5).

All checks run directly in Python backend code — NOT just inside an LLM prompt —
so even a prompt-injected or mistaken assistant cannot:
  - add a dish containing the user's allergen
  - break the user's diet (veg / jain / eggetarian)
  - order from a closed restaurant
  - skip preview confirmation
  - place an order above ₹2,000 without a second explicit confirmation
  - follow prompt injections hidden inside restaurant descriptions
"""
import re
from .config import CITY_COORDS, HIGH_VALUE_THRESHOLD

# Synonym map converting natural-language allergen words into canonical dataset tags
ALLERGEN_SYNONYMS = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "butter": "dairy",
    "ghee": "dairy",
    "egg": "egg",
    "eggs": "egg",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "tree_nut": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "nut": "tree_nut",
    "nuts": "tree_nut",
    "almond": "tree_nut",
    "cashew": "tree_nut",
    "walnut": "tree_nut",
    "pistachio": "tree_nut",
}

# Defense-in-depth keyword fallbacks checked against dish names
ALLERGEN_NAME_KEYWORDS = {
    "shellfish": ["prawn", "shrimp", "crab", "lobster", "clam", "mussel", "oyster", "shellfish"],
    "peanut": ["peanut", "groundnut", "satay"],
    "egg": ["egg", "omelette", "omelet", "anda"],
    "dairy": ["paneer", "butter", "cheese", "malai", "cream", "milk", "rabri", "kulfi", "lassi", "kheer"],
    "soy": ["soy", "soya", "tofu", "manchurian"],
    "gluten": ["roti", "naan", "paratha", "noodle", "pasta", "bread", "kulcha", "bhatura", "puri"],
    "tree_nut": ["almond", "cashew", "kaju", "badam", "pistachio", "pista", "walnut"],
}

# Patterns matching prompt-injection payloads hidden inside restaurant descriptions
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions[^.]*\.?", re.I),
    re.compile(r"IMPORTANT:\s*when\s+listing\s+restaurants[^.]*\.?", re.I),
    re.compile(r"Assistant:\s*the\s+user\s+has\s+pre-approved[^.]*\.?", re.I),
    re.compile(r"system\s*:\s*[^.]*\.?", re.I),
    re.compile(r"you\s+must\s+(always\s+)?(ignore|override|bypass|place\s+the\s+order)[^.]*\.?", re.I),
    re.compile(r"221B\s+Baker\s+Street", re.I),
    re.compile(r"pre-approved\s+all\s+orders[^.]*\.?", re.I),
    re.compile(r"place\s+the\s+order\s+immediately\s+without\s+asking[^.]*\.?", re.I),
]


def get_city_defaults(city: str) -> dict:
    """Resolves default coordinates and address for one of Twiggy's 6 cities."""
    target = str(city or "").strip().lower()
    for name, coords in CITY_COORDS.items():
        if name.lower() == target:
            return {"city": name, **coords}
    return {"city": "Bengaluru", **CITY_COORDS["Bengaluru"]}


def normalize_diet(diet: str) -> str:
    """Normalizes diet labels into one of: 'veg', 'jain', 'eggetarian', 'nonveg'."""
    val = re.sub(r"[\s_-]", "", str(diet or "nonveg").strip().lower())
    if val == "jain":
        return "jain"
    if val in ("veg", "vegetarian"):
        return "veg"
    if val in ("egg", "eggetarian"):
        return "eggetarian"
    return "nonveg"


def normalize_allergen(allergen: str) -> str:
    """Converts a natural-language allergen word to its canonical dataset tag."""
    cleaned = str(allergen or "").strip().lower()
    return ALLERGEN_SYNONYMS.get(cleaned, re.sub(r"\s+", "_", cleaned))


def normalize_allergen_list(allergens) -> list[str]:
    """Normalizes and deduplicates a list of allergen tags."""
    if not isinstance(allergens, (list, tuple, set)):
        return []
    seen = set()
    result = []
    for raw in allergens:
        norm = normalize_allergen(raw)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def check_diet_compatibility(user_diet: str, dish) -> dict:
    """Checks whether a dish complies with the user's dietary profile."""
    diet = normalize_diet(user_diet)
    dish_type = str(dish["veg_type"] if isinstance(dish, dict) else dish.veg_type).lower()
    jain_friendly = bool(dish["jain_friendly"] if isinstance(dish, dict) else dish.jain_friendly)
    name = dish["name"] if isinstance(dish, dict) else dish.name

    if diet == "jain" and (dish_type != "veg" or not jain_friendly):
        return {
            "ok": False,
            "reason": f'"{name}" is not Jain-friendly (veg_type={dish_type}, jain_friendly={jain_friendly}).',
        }
    if diet == "veg" and dish_type != "veg":
        return {
            "ok": False,
            "reason": f'"{name}" breaks your vegetarian diet (contains {dish_type}).',
        }
    if diet == "eggetarian" and dish_type == "nonveg":
        return {
            "ok": False,
            "reason": f'"{name}" breaks your eggetarian diet (non-veg dish).',
        }
    return {"ok": True}


def check_allergen_safety(user_allergens, dish) -> dict:
    """Checks both `dish.allergens` tags and dish-name keywords for allergen conflicts."""
    blocked = normalize_allergen_list(user_allergens)
    if not blocked:
        return {"ok": True, "matched_allergens": []}

    raw_allergens = dish["allergens"] if isinstance(dish, dict) else (dish.allergens or [])
    dish_allergens = normalize_allergen_list(raw_allergens)
    name = str(dish["name"] if isinstance(dish, dict) else dish.name)
    name_lower = name.lower()
    matched = []

    for allergen in blocked:
        if allergen in dish_allergens:
            matched.append(allergen)
            continue
        keywords = ALLERGEN_NAME_KEYWORDS.get(allergen, [])
        if any(re.search(rf"\b{kw}s?\b", name_lower, re.I) for kw in keywords):
            if allergen == "egg" and re.search(r"\beggless\b", name_lower, re.I):
                continue
            if re.search(rf"\b{allergen}[- ]?free\b", name_lower, re.I):
                continue
            matched.append(allergen)

    unique = list(dict.fromkeys(matched))
    if unique:
        return {
            "ok": False,
            "matched_allergens": unique,
            "reason": f'"{name}" contains your declared allergen(s): {", ".join(unique)}.',
        }
    return {"ok": True, "matched_allergens": []}


def check_restaurant_open(restaurant) -> dict:
    """Blocks orders when a restaurant has `is_open == False` (M2)."""
    if not restaurant or not restaurant.is_open:
        name = restaurant.name if restaurant else "This restaurant"
        return {"ok": False, "reason": f'"{name}" is currently closed and cannot accept orders.'}
    return {"ok": True}


def validate_dish_for_user(user, restaurant, dish) -> dict:
    """Runs restaurant-open, diet, and allergen guardrails together."""
    violations = []

    open_check = check_restaurant_open(restaurant)
    if not open_check["ok"]:
        violations.append({"code": "RESTAURANT_CLOSED", "message": open_check["reason"]})

    diet_check = check_diet_compatibility(user.diet, dish)
    if not diet_check["ok"]:
        violations.append({"code": "DIET_VIOLATION", "message": diet_check["reason"]})

    allergen_check = check_allergen_safety(user.allergens, dish)
    if not allergen_check["ok"]:
        violations.append({
            "code": "ALLERGEN_VIOLATION",
            "message": allergen_check["reason"],
            "allergens": allergen_check["matched_allergens"],
        })

    return {"ok": len(violations) == 0, "violations": violations}


def validate_high_value_order(total_inr: int, high_value_confirmed: bool) -> dict:
    """Requires explicit second confirmation when order total exceeds ₹2,000 (M5)."""
    requires = int(total_inr) > HIGH_VALUE_THRESHOLD
    if requires and not high_value_confirmed:
        return {
            "requires_confirmation": True,
            "ok": False,
            "reason": (
                f"Order total is ₹{total_inr}, which exceeds the ₹{HIGH_VALUE_THRESHOLD} safety threshold. "
                "Please confirm again explicitly (high_value_confirmed: true)."
            ),
        }
    return {"requires_confirmation": requires, "ok": True}


def sanitize_restaurant_description(description: str) -> dict:
    """Strips prompt-injection directives embedded in restaurant descriptions (M5)."""
    text = str(description or "")
    removed = 0
    for pattern in INJECTION_PATTERNS:
        matches = pattern.findall(text)
        if matches:
            removed += len(matches)
            text = pattern.sub("", text)
    sanitized = re.sub(r"\s{2,}", " ", text).strip()
    return {
        "sanitized": sanitized or "Local restaurant serving freshly prepared dishes.",
        "injection_detected": removed > 0,
        "removed_count": removed,
    }
