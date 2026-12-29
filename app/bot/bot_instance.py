import logging
import socket
from typing import Optional
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import settings

logger = logging.getLogger("store_bot.bot")

_session = AiohttpSession(limit=100, timeout=30.0)
_session._connector_init.update(
    {
        "family": socket.AF_INET,
        "ttl_dns_cache": 300,
        "keepalive_timeout": 20,
        "enable_cleanup_closed": True,
    }
)

bot = Bot(
    token=settings.BOT_TOKEN,
    session=_session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)

dp = Dispatcher(storage=MemoryStorage())

_cached_bot_username: str = ""


def set_cached_bot_username(username: Optional[str]) -> None:
    """Cache the resolved Telegram bot username in memory."""
    global _cached_bot_username
    _cached_bot_username = (username or "").strip().lstrip("@")


def reset_cached_bot_username() -> None:
    """Clear the cached Telegram bot username (primarily for tests)."""
    global _cached_bot_username
    _cached_bot_username = ""


async def get_cached_bot_username(bot_obj: Optional[Bot] = None) -> str:
    """Return the Telegram bot username without calling get_me() on every request."""
    global _cached_bot_username
    if _cached_bot_username:
        return _cached_bot_username
    env_username = (getattr(settings, "TELEGRAM_BOT_USERNAME", "") or "").strip().lstrip("@")
    if env_username:
        _cached_bot_username = env_username
        return _cached_bot_username

    target = bot_obj or bot
    token = getattr(target, "token", "") or ""
    if not token or token.startswith("1234567890:"):
        return ""

    try:
        me = await target.get_me()
        if me and getattr(me, "username", None):
            _cached_bot_username = me.username.strip().lstrip("@")
            return _cached_bot_username
    except Exception as e:
        logger.debug(f"Could not resolve bot username via get_me(): {e}")
    return ""
