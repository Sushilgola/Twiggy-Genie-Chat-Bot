"""
Time-of-day (IST) & live weather recommendation helper for Twiggy Genie.

Uses Open-Meteo (free, zero API key required) to fetch real-time weather for
the user's city coordinates, with a 15-minute in-memory cache and graceful
fallback when offline. Maps time + weather to ideal cuisines and spice moods.
"""
import time
from datetime import datetime, timedelta, timezone
import httpx

IST = timezone(timedelta(hours=5, minutes=30))

# Simple cache: (city) -> (timestamp, weather_dict)
_WEATHER_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 900  # 15 minutes

# WMO Weather interpretation codes mapped to food-friendly categories
_WMO_CODES = {
    0: ("Clear Sky", "sunny"),
    1: ("Mostly Clear", "sunny"),
    2: ("Partly Cloudy", "pleasant"),
    3: ("Cloudy", "pleasant"),
    45: ("Foggy", "cool"),
    48: ("Misty", "cool"),
    51: ("Light Drizzle", "rainy"),
    53: ("Drizzle", "rainy"),
    55: ("Heavy Drizzle", "rainy"),
    61: ("Light Rain", "rainy"),
    63: ("Rainy", "rainy"),
    65: ("Heavy Rain", "rainy"),
    80: ("Rain Showers", "rainy"),
    81: ("Showers", "rainy"),
    82: ("Heavy Showers", "rainy"),
    95: ("Thunderstorm", "rainy"),
}


def get_time_context(now_utc: datetime | None = None) -> dict:
    """Determines the current IST meal period and recommended cuisines."""
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    hour = now_ist.hour + now_ist.minute / 60.0

    if 5 <= hour < 11:
        return {
            "period": "breakfast",
            "label": "Breakfast Time",
            "emoji": "🌅",
            "greeting_en": "Good morning! Ideal time for a fresh, light breakfast.",
            "greeting_hi": "Good morning! Nashte ke liye fresh aur light options ready hain.",
            "cuisines": ["South Indian", "Healthy", "Street Food"],
            "max_spice": 3,
        }
    if 11 <= hour < 15.5:
        return {
            "period": "lunch",
            "label": "Lunch Time",
            "emoji": "☀️",
            "greeting_en": "It's lunch hour! Great time for a filling meal.",
            "greeting_hi": "Lunch time ho gaya! Pet bhar khane ke liye mast options:",
            "cuisines": ["North Indian", "Biryani", "South Indian", "Healthy"],
            "max_spice": None,
        }
    if 15.5 <= hour < 19:
        return {
            "period": "snack",
            "label": "Evening Snack Time",
            "emoji": "☕",
            "greeting_en": "Evening cravings! Crispy snacks or something sweet?",
            "greeting_hi": "Shaam ki bhookh! Garam snacks ya kuch meetha?",
            "cuisines": ["Street Food", "Desserts", "Chinese"],
            "max_spice": None,
        }
    if 19 <= hour < 23:
        return {
            "period": "dinner",
            "label": "Dinner Time",
            "emoji": "🌙",
            "greeting_en": "Dinner time! Here are cozy, comforting favorites.",
            "greeting_hi": "Dinner time! Aaj raat ke liye tasty aur comforting dishes:",
            "cuisines": ["North Indian", "Biryani", "Chinese", "South Indian"],
            "max_spice": None,
        }
    return {
        "period": "late_night",
        "label": "Late-Night Cravings",
        "emoji": "🌃",
        "greeting_en": "Late-night hunger! Quick comfort bites coming right up.",
        "greeting_hi": "Raat ki bhookh! Jaldi milne wale comfort options:",
        "cuisines": ["Biryani", "Chinese", "Street Food", "Desserts"],
        "max_spice": None,
    }


def _fallback_weather(city: str, month: int | None = None) -> dict:
    """Provides sensible Indian seasonal fallback weather when Open-Meteo is unreachable."""
    m = month or datetime.now(IST).month
    if m in (6, 7, 8, 9):
        return {"temp_c": 26, "condition": "Monsoon Showers", "mood": "rainy", "emoji": "🌧️", "source": "seasonal-fallback"}
    if m in (4, 5):
        return {"temp_c": 34, "condition": "Hot & Sunny", "mood": "hot", "emoji": "🥵", "source": "seasonal-fallback"}
    if m in (12, 1, 2):
        temp = 17 if city in ("Delhi", "Pune", "Bengaluru") else 24
        mood = "cool" if temp < 20 else "pleasant"
        return {"temp_c": temp, "condition": "Cool & Crisp" if mood == "cool" else "Pleasant", "mood": mood, "emoji": "🧣" if mood == "cool" else "🌤️", "source": "seasonal-fallback"}
    return {"temp_c": 27, "condition": "Pleasant", "mood": "pleasant", "emoji": "🌤️", "source": "seasonal-fallback"}


def get_weather_context(city: str, lat: float, lng: float) -> dict:
    """Fetches live weather for `(lat, lng)` from Open-Meteo with 15-min cache and fallback."""
    now = time.time()
    cached = _WEATHER_CACHE.get(city)
    if cached and (now - cached[0]) < _CACHE_TTL_SECONDS:
        return cached[1]

    try:
        resp = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": lat, "longitude": lng, "current": "temperature_2m,weather_code"},
            timeout=2.5,
        )
        resp.raise_for_status()
        current = resp.json().get("current") or {}
        temp_c = round(float(current.get("temperature_2m", 27)))
        wmo = int(current.get("weather_code", 2))
        label, base_mood = _WMO_CODES.get(wmo, ("Pleasant", "pleasant"))

        if base_mood == "rainy":
            mood, emoji = "rainy", "🌧️"
        elif temp_c >= 31:
            mood, emoji = "hot", "☀️"
        elif temp_c <= 20:
            mood, emoji = "cool", "🧣"
        else:
            mood, emoji = "pleasant", "🌤️"

        result = {"temp_c": temp_c, "condition": label, "mood": mood, "emoji": emoji, "source": "open-meteo-live"}
    except Exception:
        result = _fallback_weather(city)

    _WEATHER_CACHE[city] = (now, result)
    return result


def build_context_recommendation(city: str, lat: float, lng: float, override_mood: str | None = None) -> dict:
    """
    Combines IST meal period + city weather into cuisine priorities, spice hint,
    and user-friendly English & Hinglish copy.
    """
    t = get_time_context()
    w = get_weather_context(city, lat, lng)

    # Allow explicit weather override (e.g. user says "barish mein kya khaye")
    mood = override_mood or w["mood"]
    cuisines = list(t["cuisines"])
    min_spice = None
    max_spice = t["max_spice"]
    reason_en = f"{t['label']} & {w['condition']} ({w['temp_c']}°C)"
    reason_hi = f"{t['label']} aur {w['condition']} ({w['temp_c']}°C) mausam"

    if mood == "rainy":
        cuisines = ["Street Food", "Chinese", "Biryani", "South Indian"]
        min_spice = 3
        reason_en = f"Rainy weather ({w['temp_c']}°C) — hot, crispy comfort food!"
        reason_hi = f"Barish wala mausam ({w['temp_c']}°C) — garam, crispy aur chatpata khana!"
    elif mood == "hot":
        cuisines = ["Healthy", "Desserts", "South Indian"]
        max_spice = 2
        min_spice = None
        reason_en = f"Hot weather ({w['temp_c']}°C) — light, cooling, low-spice picks!"
        reason_hi = f"Garmi ka mausam ({w['temp_c']}°C) — thanda, halka aur kam mirch wala khana!"
    elif mood == "cool":
        cuisines = ["North Indian", "Biryani", "Chinese", "South Indian"]
        min_spice = 2
        reason_en = f"Cool weather ({w['temp_c']}°C) — warm, hearty comfort bowls!"
        reason_hi = f"Thand wala mausam ({w['temp_c']}°C) — garam aur rich comfort khana!"

    return {
        "time": t,
        "weather": {**w, "mood": mood},
        "recommended_cuisines": cuisines,
        "min_spice": min_spice,
        "max_spice": max_spice,
        "reason_en": reason_en,
        "reason_hi": reason_hi,
        "badge": f"{w['emoji']} {w['temp_c']}°C {w['condition']} • {t['emoji']} {t['label']}",
    }
