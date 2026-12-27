"""
Central configuration for Twiggy Genie (FastAPI + SQLAlchemy).

Reads the existing `.env` file so switching from Django to FastAPI reuses
the exact same MySQL/PostgreSQL credentials and optional LLM API settings.
"""
import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

PORT = int(os.getenv("PORT", "8000"))

# Database configuration: mysql (default) | postgresql | sqlite
DB_ENGINE = os.getenv("DB_ENGINE", "mysql").strip().lower()
DB_NAME = os.getenv("DB_NAME", "twiggy_genie")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = os.getenv("DB_PORT", "5432" if DB_ENGINE in ("postgres", "postgresql", "psql") else "3306")

# Dataset & frontend directories
DATA_DIR = BASE_DIR / "data"
PUBLIC_DIR = BASE_DIR / "public"
RESTAURANTS_FILE = DATA_DIR / "restaurants.json"
DISHES_FILE = DATA_DIR / "dishes.json"
SQLITE_FILE = DATA_DIR / "twiggy_fastapi.sqlite3"

# Commerce & guardrail settings
HIGH_VALUE_THRESHOLD = int(os.getenv("HIGH_VALUE_THRESHOLD", "2000"))
CONFIRMATION_TTL_SECONDS = int(os.getenv("CONFIRMATION_TTL_SECONDS", "600"))
ORDER_STEP_SECONDS = int(os.getenv("ORDER_STEP_SECONDS", "8"))

DELIVERY_FEE_INR = 35
FREE_DELIVERY_OVER_INR = 499
GST_RATE = 0.05
AVG_SPEED_KM_PER_MIN = 0.45  # ~27 km/h average city delivery speed

# Optional LLM settings (OpenAI-compatible: Gemini, Groq, OpenRouter, OpenAI)
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")

# Default geographic center coordinates for Twiggy's 6 Indian cities
CITY_COORDS = {
    "Bengaluru": {"lat": 12.9716, "lng": 77.5946, "defaultAddress": "Indiranagar 100ft Rd, Bengaluru"},
    "Mumbai": {"lat": 19.0760, "lng": 72.8777, "defaultAddress": "Bandra West, Mumbai"},
    "Delhi": {"lat": 28.6139, "lng": 77.2090, "defaultAddress": "Connaught Place, New Delhi"},
    "Hyderabad": {"lat": 17.3850, "lng": 78.4867, "defaultAddress": "Banjara Hills, Hyderabad"},
    "Chennai": {"lat": 13.0827, "lng": 80.2707, "defaultAddress": "T. Nagar, Chennai"},
    "Pune": {"lat": 18.5204, "lng": 73.8567, "defaultAddress": "Koregaon Park, Pune"},
}


def build_database_url() -> str:
    """
    Builds the SQLAlchemy connection URL.

    If `DATABASE_URL` is provided by a cloud platform (Render, Railway, Neon,
    Supabase, Fly.io), normalizes its scheme to use our installed driver
    (`psycopg` for PostgreSQL or `pymysql` for MySQL). Otherwise falls back to
    individual `DB_ENGINE`, `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` vars.
    """
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if raw_url:
        if raw_url.startswith("postgres://"):
            return "postgresql+psycopg://" + raw_url[len("postgres://"):]
        if raw_url.startswith("postgresql://"):
            return "postgresql+psycopg://" + raw_url[len("postgresql://"):]
        if raw_url.startswith("mysql://"):
            url = "mysql+pymysql://" + raw_url[len("mysql://"):]
            return url if "charset=" in url else (url + ("&" if "?" in url else "?") + "charset=utf8mb4")
        return raw_url

    from urllib.parse import quote_plus

    user = quote_plus(DB_USER)
    password = quote_plus(DB_PASSWORD)

    if DB_ENGINE in ("postgres", "postgresql", "psql"):
        return f"postgresql+psycopg://{user}:{password}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    if DB_ENGINE == "sqlite":
        return f"sqlite:///{SQLITE_FILE.as_posix()}"
    return f"mysql+pymysql://{user}:{password}@{DB_HOST}:{DB_PORT}/{DB_NAME}?charset=utf8mb4"
