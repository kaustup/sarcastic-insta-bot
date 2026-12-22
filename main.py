"""Entry point — pure background process. No FastAPI, no HTTP port."""
import asyncio
import logging
import signal
import sys

import config
from ig_handler import start_listener

log = logging.getLogger("bot")


async def _run() -> None:
    task = asyncio.create_task(start_listener())
    loop = asyncio.get_running_loop()
    # Graceful SIGTERM/SIGINT (Discloud/Docker stop): cancel the poll loop
    # so the in-flight send/image can finish unwinding instead of being
    # hard-killed mid-write. Windows only supports SIGINT this way.
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, task.cancel)
        except (NotImplementedError, RuntimeError, ValueError):
            pass
    try:
        await task
    except asyncio.CancelledError:
        log.info("[BOT] shutdown requested, stopped cleanly")
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


def main() -> int:
    logging.basicConfig(
        level=getattr(logging, config.LOG_LEVEL, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    missing = config.missing_required()
    if missing:
        # Fail fast: missing config cannot fix itself. The platform
        # supervisor (Discloud/Docker/systemd) restarts the process once
        # the env vars are set in the dashboard.
        log.error("[BOT] missing required env vars: %s — set them in .env/dashboard and restart", missing)
        return 1
    log.info("[BOT] Starting Instagram bot...")
    log.info(
        "[BOT] user=%s bot_mention=@%s owner=%s poll=%ss threads=%s images=%s",
        config.INSTA_USERNAME,
        config.BOT_USERNAME,
        config.OWNER_USERNAME,
        config.POLL_INTERVAL_SEC,
        config.THREAD_LIMIT,
        "on" if config.IMAGE_ENABLED_DEFAULT else "off",
    )
    log.info("[BOT] admin commands via group chat from owner only: "
             "!health !stats !pause !resume !imagegenon !imagegenoff")
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        log.info("[BOT] interrupted, bye")
    return 0


if __name__ == "__main__":
    sys.exit(main())
