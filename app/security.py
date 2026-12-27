"""
Password hashing and opaque Bearer token utilities.

Uses Python's built-in `hashlib.pbkdf2_hmac` + `hmac.compare_digest` so there
are zero native C/Rust password-hashing dependencies to install on Windows.
"""
import hashlib
import hmac
import secrets


def hash_password(password: str) -> str:
    """Hashes a plaintext password using PBKDF2-HMAC-SHA256 with a random salt."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}:{digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifies a plaintext password against a stored `salt:digest` string in constant time."""
    if not stored_hash or ":" not in stored_hash:
        return False
    salt, expected = stored_hash.split(":", 1)
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hmac.compare_digest(derived, expected)


def make_id(prefix: str, nbytes: int = 12) -> str:
    """Generates a cryptographically secure random identifier with a readable prefix."""
    return f"{prefix}_{secrets.token_hex(nbytes)}"


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Extracts a Bearer token string from an HTTP Authorization header."""
    header = authorization_header or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None
