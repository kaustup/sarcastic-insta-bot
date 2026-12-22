"""Groq API calls with sarcastic persona.

Hard limits are enforced in code (input truncation, word cap, timeout),
not just requested in the prompt, so a weird model reply can never turn
into a paragraph in the group chat.
"""
import logging

import httpx
from groq import Groq

import config

log = logging.getLogger("ai_handler")

_client = None

MAX_USER_CHARS = 500
MAX_HISTORY_CHARS = 200
MAX_REPLY_WORDS = 15
MAX_REPLY_CHARS = 280
_FALLBACK = "lol brain died, try again later."


def _get_client():
    global _client
    if _client is None:
        if not config.GROQ_API_KEY:
            raise RuntimeError("GROQ_API_KEY is not set")
        # Explicit timeout/retries: a hung Groq call must not wedge the
        # poll loop forever (callers run this in a thread).
        try:
            _client = Groq(api_key=config.GROQ_API_KEY, timeout=20.0, max_retries=2)
        except Exception as e:
            # httpx env parsing (e.g. an IPv6 entry in NO_PROXY) can crash
            # construction before any request; retry ignoring env proxies.
            log.warning("[ai] Groq client init failed (%s); retrying with trust_env=False", e)
            _client = Groq(
                api_key=config.GROQ_API_KEY,
                http_client=httpx.Client(trust_env=False, timeout=20.0),
                max_retries=2,
            )
    return _client


def _sanitize_reply(text: str) -> str:
    """Lowercase, single-line, <=15 words / <=280 chars."""
    text = " ".join((text or "").split()).strip().lower().strip("\"'")
    words = text.split()
    if len(words) > MAX_REPLY_WORDS:
        text = " ".join(words[:MAX_REPLY_WORDS])
    return text[:MAX_REPLY_CHARS].strip()


def generate_reply(user_message: str, sender_username: str, history: list | None = None) -> str:
    """Sync Groq call. Returns lowercase roast, hard-capped at 15 words."""
    history = history or []
    lines = []
    for h in history[-5:]:
        try:
            who = str(h.get("sender", "user"))[:40]
            what = str(h.get("text", ""))[:MAX_HISTORY_CHARS]
        except Exception:
            continue
        if what:
            lines.append(f"{who}: {what}")
    latest = f"{sender_username or 'user'}: {(user_message or '')[:MAX_USER_CHARS]}"
    transcript = "Conversation so far:\n" + "\n".join(lines + [latest]) if lines else latest

    messages = [
        {"role": "system", "content": config.SYSTEM_PROMPT},
        {"role": "user", "content": transcript + "\nReply to the last message only, as the bot."},
    ]

    try:
        client = _get_client()
        resp = client.chat.completions.create(
            messages=messages,
            model=config.GROQ_MODEL,
            temperature=0.9,
            max_tokens=100,
        )
        text = _sanitize_reply(resp.choices[0].message.content or "")
        return text if text else _FALLBACK
    except Exception:
        log.exception("[ai] groq error")
        return _FALLBACK
