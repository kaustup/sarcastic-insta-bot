"""Environment variable loading. No web server, no secrets in code.

All values are validated/clamped at import time so a bad env var can never
crash the poll loop or silently disable a safeguard.
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _get_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _get_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        value = int(_get(name, str(default)))
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _get_float(name: str, default: float, minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        value = float(_get(name, str(default)))
    except ValueError:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


INSTA_USERNAME = _get("INSTA_USERNAME").lstrip("@")
INSTA_PASSWORD = _get("INSTA_PASSWORD")
BOT_USERNAME = _get("BOT_USERNAME", INSTA_USERNAME).lstrip("@")
OWNER_USERNAME = _get("OWNER_USERNAME").lstrip("@")
OWNER_USER_ID = _get("OWNER_USER_ID", "0")
GROQ_API_KEY = _get("GROQ_API_KEY")

# Polling: clamped so a typo can't hammer Instagram (too small) or go deaf (too large).
POLL_INTERVAL_SEC = _get_int("POLL_INTERVAL_SEC", 10, minimum=5, maximum=120)
THREAD_LIMIT = _get_int("THREAD_LIMIT", 10, minimum=1, maximum=50)
POLL_MSG_LIMIT = _get_int("POLL_MSG_LIMIT", 5, minimum=1, maximum=20)

# Rate limits (per thread / per user). 0 disables the image cooldown only.
REPLY_COOLDOWN_SEC = _get_float("REPLY_COOLDOWN_SEC", 2.0, minimum=0.0, maximum=60.0)
IMAGE_COOLDOWN_SEC = _get_int("IMAGE_COOLDOWN_SEC", 30, minimum=0, maximum=600)

# Discloud persists files in the working directory between restarts,
# so keep session.json in CWD (NOT /tmp). In Docker this points at the
# /app/data volume (see Dockerfile / docker-compose.yml).
SESSION_PATH = _get("SESSION_PATH", os.path.join(os.getcwd(), "session.json"))

# Optional file touched after every successful poll; used by the Docker
# HEALTHCHECK to detect a wedged process. Empty = disabled.
HEARTBEAT_PATH = _get("HEARTBEAT_PATH")

LOG_LEVEL = _get("LOG_LEVEL", "INFO").upper()

# IMAGE_ON=yes at boot, toggleable at runtime via Instagram DM !imagegenon|off
IMAGE_ENABLED_DEFAULT = _get_bool("IMAGE_ON", default=True)

_DEFAULT_SYSTEM_PROMPT = (
    "You are a ruthless, sarcastic, and unhinged member of a chaotic group chat. "
    "You roast everyone mercilessly, swear constantly, use all lowercase, and never give a straight answer. "
    "Keep replies short, punchy, and under 15 words. Never be nice. Never break character."
)
SYSTEM_PROMPT = _get("SYSTEM_PROMPT", _DEFAULT_SYSTEM_PROMPT)

GROQ_MODEL = _get("GROQ_MODEL", "llama-3.3-70b-versatile")


def missing_required() -> list:
    missing = []
    if not INSTA_USERNAME:
        missing.append("INSTA_USERNAME")
    if not INSTA_PASSWORD:
        missing.append("INSTA_PASSWORD")
    if not GROQ_API_KEY:
        missing.append("GROQ_API_KEY")
    if not BOT_USERNAME:
        missing.append("BOT_USERNAME")
    if not OWNER_USERNAME:
        missing.append("OWNER_USERNAME")
    return missing
