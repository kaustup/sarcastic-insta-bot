"""Instagram client, message listener, mention detection.

Pure background process — no HTTP, no FastAPI. Admin commands are typed
directly in any group chat the bot is part of, owner-only.

Robustness notes:
- Seen-message IDs are a bounded FIFO (never bulk-cleared, which used to
  make the bot re-reply to recent messages after a restart of the set).
- Chat history is captured *before* the current message is appended, and
  messages are appended as they are handled — so a reply never sees
  "future" messages from the same poll batch.
- A saved session is validated before falling back to password login,
  and re-login only happens after repeated poll failures (logging in on
  every error is a fast way to get the account challenged).
- Transient failures retry with capped exponential backoff.
"""
import asyncio
import logging
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path

import config
from ai_handler import generate_reply
from image_handler import generate_image

log = logging.getLogger("ig_handler")

# Admin state (module-level, in memory) — single source of truth.
PAUSED: bool = False
IMAGE_GEN_ENABLED: bool = config.IMAGE_ENABLED_DEFAULT

start_time: float = time.time()
last_poll_ts: float = 0.0
last_reply_ts: float = 0.0
last_activity_ts: float = 0.0
stats = {"seen": 0, "replies": 0, "images": 0, "errors": 0}

_cl = None
_bot_user_id = None
_owner_user_id = None

MAX_SEEN_IDS = 5000
_seen_ids: dict = {}  # mid -> None, insertion-ordered (FIFO eviction)
_history: dict = defaultdict(lambda: deque(maxlen=5))
_first_poll_done = False

_last_reply_by_thread: dict = {}
_last_image_by_user: dict = {}


def __getattr__(name: str):
    # Backwards compat for old imports: ig_handler.paused / .image_enabled
    # read the canonical state instead of a second, drift-prone copy.
    if name == "paused":
        return PAUSED
    if name == "image_enabled":
        return IMAGE_GEN_ENABLED
    raise AttributeError(name)


def _mention_re() -> re.Pattern | None:
    if not config.BOT_USERNAME:
        return None
    return re.compile(r"@" + re.escape(config.BOT_USERNAME.lower()) + r"(?![a-z0-9_])", re.IGNORECASE)


def is_mentioned(text: str) -> bool:
    if not text:
        return False
    pattern = _mention_re()
    return bool(pattern and pattern.search(text))


def is_admin(user_id, sender_username: str = "") -> bool:
    """Owner-only gate. Checks numeric ID first, falls back to username."""
    # 1) Resolved owner ID from login
    if _owner_user_id is not None and user_id is not None:
        try:
            if str(user_id) == str(_owner_user_id):
                return True
        except Exception:
            pass
    # 2) OWNER_USER_ID env (if user filled it in)
    if config.OWNER_USER_ID and config.OWNER_USER_ID != "0" and user_id is not None:
        try:
            if str(user_id) == str(config.OWNER_USER_ID):
                return True
        except Exception:
            pass
    # 3) Username fallback (sender name from thread users)
    if sender_username and config.OWNER_USERNAME:
        if sender_username.strip().lower().lstrip("@") == config.OWNER_USERNAME.strip().lower().lstrip("@"):
            return True
    return False


def _msg_text(msg) -> str:
    return (getattr(msg, "text", None) or "").strip()


def _msg_id(msg, thread_id) -> str:
    mid = getattr(msg, "id", None)
    if mid:
        return f"{thread_id}:{mid}"
    ts = getattr(msg, "timestamp", 0)
    return f"{thread_id}:{getattr(msg, 'user_id', '?')}:{ts}:{_msg_text(msg)[:40]}"


def _mark_seen(mid: str) -> None:
    """Mark seen with FIFO eviction — never bulk-clear (that replays replies)."""
    if mid in _seen_ids:
        return
    _seen_ids[mid] = None
    while len(_seen_ids) > MAX_SEEN_IDS:
        _seen_ids.pop(next(iter(_seen_ids)), None)


def _remember(thread_id, sender, text) -> None:
    try:
        _history[thread_id].append({"sender": sender, "text": text})
    except Exception:
        pass


def _username_for(thread, user_id) -> str:
    try:
        for u in getattr(thread, "users", []) or []:
            if str(getattr(u, "pk", "")) == str(user_id):
                return getattr(u, "username", str(user_id)) or str(user_id)
    except Exception:
        pass
    return str(user_id)


_ADMIN_TOKENS = ("!health", "!status", "!pause", "!resume", "!stats", "!imagegenon", "!imagegenoff")


def _admin_command(text: str) -> str | None:
    """Return admin command token if text starts with '!', else None.

    Handles optional leading @bot mention (e.g. '@bot !pause' still counts).
    """
    if not text:
        return None
    t = text.strip().lower()
    pattern = _mention_re()
    if pattern is not None:
        t = pattern.sub("", t, count=1).strip().lstrip(":").strip() if t.startswith("@") else t
    if not t.startswith("!"):
        return None
    token = t.split()[0]
    return token if token in _ADMIN_TOKENS else None


def _get_client():
    global _cl
    if _cl is None:
        from instagrapi import Client

        _cl = Client()
        # Random-ish pacing between requests lowers challenge risk.
        try:
            _cl.delay_range = [1, 3]
        except Exception:
            pass
    return _cl


def _chmod_600(path: str) -> None:
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def login_sync():
    """Blocking login. Session persisted to SESSION_PATH (session.json).

    If a saved session exists it is validated first; the password is only
    used when there is no usable session. Raises on failure — poll_loop
    owns the retry/backoff policy.
    """
    global _bot_user_id, _owner_user_id
    cl = _get_client()
    session_loaded = False
    if os.path.exists(config.SESSION_PATH):
        try:
            cl.load_settings(config.SESSION_PATH)
            session_loaded = True
            log.info("[ig] loaded session from %s", config.SESSION_PATH)
        except Exception as e:
            log.warning("[ig] load_settings failed, will password-login: %s", e)

    logged_in = False
    if session_loaded:
        try:
            cl.account_info()
            logged_in = True
            log.info("[ig] saved session still valid, skipping password login")
        except Exception as e:
            log.warning("[ig] saved session rejected (%s), password login", e)

    if not logged_in:
        try:
            from instagrapi.exceptions import ChallengeRequired, TwoFactorRequired
        except Exception:  # older/newer instagrapi without these names
            ChallengeRequired = TwoFactorRequired = ()  # type: ignore[assignment]
        try:
            cl.login(config.INSTA_USERNAME, config.INSTA_PASSWORD)
        except ChallengeRequired as e:  # type: ignore[misc]
            raise RuntimeError(
                "Instagram served a checkpoint/challenge. Log into the bot "
                "account in a browser, clear it, then restart the bot. "
                f"Original: {e}"
            ) from e
        except TwoFactorRequired as e:  # type: ignore[misc]
            raise RuntimeError(
                "Bot account has 2FA enabled, which this bot does not support. "
                f"Disable 2FA on the burner account. Original: {e}"
            ) from e

    try:
        cl.dump_settings(config.SESSION_PATH)
        _chmod_600(config.SESSION_PATH)
        log.info("[ig] session saved to %s", config.SESSION_PATH)
    except Exception as e:
        log.warning("[ig] dump_settings failed: %s", e)
    try:
        _bot_user_id = int(cl.user_id)
    except Exception:
        _bot_user_id = None
    try:
        _owner_user_id = int(cl.user_id_from_username(config.OWNER_USERNAME))
        log.info("[ig] owner %s -> %s", config.OWNER_USERNAME, _owner_user_id)
    except Exception as e:
        log.warning("[ig] owner resolve failed (username fallback still works): %s", e)
        _owner_user_id = None
    log.info("[ig] logged in as %s bot_id=%s", config.INSTA_USERNAME, _bot_user_id)
    return cl


def _poll_once_sync():
    """Blocking single poll. Returns list of (thread_id, msg, text, user_id, sender)."""
    global last_poll_ts
    cl = _get_client()
    out = []
    threads = cl.direct_threads(amount=config.THREAD_LIMIT)
    last_poll_ts = time.time()
    for th in threads:
        tid = str(getattr(th, "id", ""))
        if not tid:
            continue
        try:
            msgs = cl.direct_messages(tid, amount=config.POLL_MSG_LIMIT)
        except Exception as e:
            log.warning("[ig] direct_messages failed %s: %s", tid, e)
            continue
        for m in reversed(msgs or []):  # oldest first
            mid = _msg_id(m, tid)
            if mid in _seen_ids:
                continue
            _mark_seen(mid)
            stats["seen"] += 1
            text = _msg_text(m)
            if not text:
                continue
            uid = getattr(m, "user_id", None)
            sender = _username_for(th, uid)
            out.append((tid, m, text, str(uid), sender))
    return out


async def _handle_item(thread_id, text, user_id, sender):
    """Group-chat message handler. Admin commands first, then @mentions."""
    global last_reply_ts, last_activity_ts, PAUSED, IMAGE_GEN_ENABLED
    last_activity_ts = time.time()
    # Context = everything *before* this message; then record this message
    # for future replies (including non-mentions / admin commands).
    hist = list(_history.get(thread_id, []))
    _remember(thread_id, sender, text)
    low = text.lower()

    # --- 1) admin commands in group chat: must start with '!' + owner-only ---
    cmd = _admin_command(text)
    if cmd is not None:
        if not is_admin(user_id, sender):
            return  # non-owner !command: ignore completely, no reply
        if cmd == "!pause":
            PAUSED = True
            await _send_text(thread_id, "paused. touch grass while im gone.")
            return
        if cmd == "!resume":
            PAUSED = False
            await _send_text(thread_id, "im back. unfortunately for you.")
            return
        if cmd == "!imagegenoff":
            IMAGE_GEN_ENABLED = False
            await _send_text(thread_id, "image gen off. words only, try to keep up.")
            return
        if cmd == "!imagegenon":
            IMAGE_GEN_ENABLED = True
            await _send_text(thread_id, "image gen on. prepare to be disappointed visually.")
            return
        if cmd == "!stats":
            await _send_text(thread_id, _stats_text())
            return
        if cmd in ("!health", "!status"):
            await _send_text(thread_id, _health_text())
            return

    # --- 2) paused: skip all @mention responses, admin already handled above ---
    if PAUSED:
        return

    # --- 3) public: only on mention, never self-reply ---
    if not is_mentioned(text):
        return
    if _bot_user_id is not None and str(user_id) == str(_bot_user_id):
        return

    # per-thread reply cooldown (instead of one global lock-up)
    now = time.time()
    gap = now - _last_reply_by_thread.get(thread_id, 0.0)
    if gap < config.REPLY_COOLDOWN_SEC:
        await asyncio.sleep(config.REPLY_COOLDOWN_SEC - gap)

    # image path
    if "!image" in low:
        if not IMAGE_GEN_ENABLED:
            await _send_text(thread_id, "image gen is off, cry about it.")
            return
        last_img = _last_image_by_user.get(str(user_id), 0.0)
        if config.IMAGE_COOLDOWN_SEC > 0 and time.time() - last_img < config.IMAGE_COOLDOWN_SEC:
            wait = int(config.IMAGE_COOLDOWN_SEC - (time.time() - last_img))
            await _send_text(thread_id, f"chill, image gen recharges in {wait}s.")
            return
        prompt = _extract_image_prompt(text)
        if not prompt:
            await _send_text(thread_id, "give me a prompt after !image, genius.")
            return
        try:
            path = await generate_image(prompt)
            if await _send_photo(thread_id, path):
                stats["images"] += 1
                _last_image_by_user[str(user_id)] = time.time()
                _last_reply_by_thread[thread_id] = time.time()
                last_reply_ts = time.time()
        except Exception as e:
            log.warning("[ig] image fail: %s", e)
            stats["errors"] += 1
            await _send_text(thread_id, "image gen failed, just like your ideas.")
        return

    # ai reply (run blocking groq call in thread)
    clean = _strip_mention(text)
    try:
        reply = await asyncio.to_thread(generate_reply, clean, sender, hist)
    except Exception as e:
        log.warning("[ig] ai fail: %s", e)
        stats["errors"] += 1
        reply = "lol brain lag, try again."
    if await _send_text(thread_id, reply):
        stats["replies"] += 1
        _last_reply_by_thread[thread_id] = time.time()
        last_reply_ts = time.time()


def _extract_image_prompt(text: str) -> str:
    low = text.lower()
    idx = low.find("!image")
    if idx < 0:
        return ""
    prompt = text[idx + len("!image"):].strip().lstrip(":").strip()
    return _strip_mention(prompt).strip()


def _strip_mention(text: str) -> str:
    pattern = _mention_re()
    stripped = pattern.sub("", text) if pattern else text
    return stripped.strip() or text


async def _send_text(thread_id, text: str) -> bool:
    cl = _get_client()
    try:
        await asyncio.to_thread(cl.direct_send, text, thread_ids=[thread_id])
        return True
    except Exception as e:
        log.warning("[ig] send failed: %s", e)
        stats["errors"] += 1
        return False


async def _send_photo(thread_id, path: str) -> bool:
    cl = _get_client()
    ok = False
    try:
        await asyncio.to_thread(cl.direct_send_photo, path, thread_ids=[thread_id])
        ok = True
    except Exception as e:
        log.warning("[ig] send_photo failed: %s", e)
        stats["errors"] += 1
    finally:
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except Exception:
            pass
    return ok


def _health_text() -> str:
    up = int(time.time() - start_time)
    poll_ago = int(time.time() - last_poll_ts) if last_poll_ts else -1
    return f"ok. up {up}s. paused={PAUSED} images={'on' if IMAGE_GEN_ENABLED else 'off'} last_poll={poll_ago}s ago."


def _stats_text() -> str:
    up = int(time.time() - start_time)
    act_ago = int(time.time() - last_activity_ts) if last_activity_ts else -1
    return (
        f"seen={stats['seen']} replies={stats['replies']} images={stats['images']} "
        f"errors={stats['errors']} up={up}s paused={PAUSED} last_activity={act_ago}s ago."
    )


def get_status() -> dict:
    return {
        "paused": PAUSED,
        "image_enabled": IMAGE_GEN_ENABLED,
        "uptime_sec": int(time.time() - start_time),
        "last_poll_sec_ago": int(time.time() - last_poll_ts) if last_poll_ts else -1,
        "last_activity_sec_ago": int(time.time() - last_activity_ts) if last_activity_ts else -1,
        "owner_resolved": _owner_user_id is not None,
        "bot_user_id": _bot_user_id,
        **stats,
    }


def set_paused(v: bool):
    global PAUSED
    PAUSED = v


def set_image_enabled(v: bool):
    global IMAGE_GEN_ENABLED
    IMAGE_GEN_ENABLED = v


def _touch_heartbeat() -> None:
    if not config.HEARTBEAT_PATH:
        return
    try:
        Path(config.HEARTBEAT_PATH).parent.mkdir(parents=True, exist_ok=True)
        Path(config.HEARTBEAT_PATH).touch()
    except Exception as e:
        log.warning("[ig] heartbeat touch failed: %s", e)


def _backoff(base: int, failures: int) -> int:
    """Capped exponential backoff: base, 2*base, 4*base, ... max 120s."""
    return min(120, base * (2 ** min(failures, 6)))


async def poll_loop():
    global _first_poll_done
    # Initial login with capped exponential backoff; config errors are
    # fail-fast in main.py, so reaching here means transient IG failures.
    login_failures = 0
    while True:
        try:
            await asyncio.to_thread(login_sync)
            break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            login_failures += 1
            delay = _backoff(5, login_failures - 1)
            log.warning("[ig] login failed (%s), retry in %ss: %s", login_failures, delay, e)
            stats["errors"] += 1
            await asyncio.sleep(delay)

    poll_failures = 0
    while True:
        delay = max(5, config.POLL_INTERVAL_SEC)
        try:
            items = await asyncio.to_thread(_poll_once_sync)
            poll_failures = 0
            _touch_heartbeat()
            if not _first_poll_done:
                # cold start: remember context, reply to nothing
                _first_poll_done = True
                for thread_id, _m, text, _uid, sender in items:
                    _remember(thread_id, sender, text)
                log.info("[ig] cold start, marked %s existing msgs seen (no replies)", len(items))
            else:
                for thread_id, _m, text, uid, sender in items:
                    try:
                        await _handle_item(thread_id, text, uid, sender)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("[ig] handle error")
                        stats["errors"] += 1
        except asyncio.CancelledError:
            log.info("[ig] poll loop stopping")
            raise
        except Exception:
            poll_failures += 1
            delay = _backoff(max(5, config.POLL_INTERVAL_SEC), poll_failures - 1)
            log.exception("[ig] poll error (attempt %s, next in %ss)", poll_failures, delay)
            stats["errors"] += 1
            # Only re-login after repeated failures — re-logging in on every
            # transient network blip invites Instagram challenges.
            if poll_failures >= 3:
                poll_failures = 0
                try:
                    await asyncio.to_thread(login_sync)
                    log.info("[ig] re-login after repeated poll failures ok")
                except Exception:
                    log.exception("[ig] re-login failed, backing off until next loop")
        await asyncio.sleep(delay)


async def start_listener():
    """Entry point for main.py — runs the poll loop forever."""
    log.info("[ig] listener starting...")
    await poll_loop()
