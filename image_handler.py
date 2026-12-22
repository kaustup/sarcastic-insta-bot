"""Pollinations image generation. No API key needed.

Downloads are validated by magic bytes (not just Content-Type/size), so an
HTML error/queue page can never be posted to the chat as a "photo".
"""
import asyncio
import logging
import os
import tempfile
import urllib.parse
import uuid

import httpx

log = logging.getLogger("image_handler")

WIDTH = 1024
HEIGHT = 1024
MAX_BYTES = 10 * 1024 * 1024
_ATTEMPTS = 2


def _is_image_bytes(data: bytes) -> bool:
    if not data:
        return False
    if data[:3] == b"\xff\xd8\xff":  # JPEG
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":  # PNG
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":  # WebP
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):  # GIF
        return True
    return False


async def generate_image(prompt: str) -> str:
    """Download Pollinations image to temp dir, return local path."""
    clean = (prompt or "").strip()
    if not clean:
        raise ValueError("empty image prompt")
    if len(clean) > 500:
        clean = clean[:500]
    encoded = urllib.parse.quote(clean)
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width={WIDTH}&height={HEIGHT}&nologo=true&model=flux"
    )
    out_path = os.path.join(tempfile.gettempdir(), f"ig_img_{uuid.uuid4().hex}.jpg")
    timeout = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)

    last_err: Exception | None = None
    # Attempt 1 honors env proxies; attempt 2 ignores them (httpx env
    # parsing can crash on quirky NO_PROXY values, e.g. IPv6 entries).
    for attempt, trust_env in enumerate((True, False), start=1):
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, trust_env=trust_env) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                if len(resp.content) > MAX_BYTES:
                    raise RuntimeError("pollinations image too large")
                if not _is_image_bytes(resp.content):
                    raise RuntimeError(
                        f"pollinations returned non-image (content-type={resp.headers.get('content-type', '')!r})"
                    )
                with open(out_path, "wb") as f:
                    f.write(resp.content)
            return out_path
        except Exception as e:  # noqa: BLE001 - retried once, then re-raised
            last_err = e
            log.warning("[image] attempt %s/%s failed: %s", attempt, _ATTEMPTS, e)
            if attempt < _ATTEMPTS:
                await asyncio.sleep(2)
    raise RuntimeError(f"image generation failed: {last_err}")
