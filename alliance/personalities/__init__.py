"""Private Telegram rendering context, isolated per worker task."""

from contextlib import contextmanager
from contextvars import ContextVar

from .base import Personality, registry
from .default import DEFAULT
from .excessive_emojis import EXCESSIVE_EMOJIS
from .gaslighter import GASLIGHTER
from .nonchalant import NONCHALANT
from .ragebait import RAGEBAIT
from .sg_xmm import SG_XMM

PERSONALITIES = registry(
    DEFAULT, RAGEBAIT, SG_XMM, NONCHALANT, GASLIGHTER, EXCESSIVE_EMOJIS
)
_current = ContextVar("personality", default=DEFAULT)


def resolve(identifier):
    return PERSONALITIES.get(identifier, DEFAULT)


async def recipient(tx, tg):
    if tg <= 0:
        return DEFAULT
    row = await tx.one(
        """SELECT personality FROM player_preferences JOIN players ON players.id=player
           WHERE players.tg=?""",
        tg,
    )
    return resolve(row["personality"]) if row else DEFAULT


@contextmanager
def using(style: Personality):
    token = _current.set(style)
    try:
        yield
    finally:
        _current.reset(token)


def render(personality: Personality, key: str, **values) -> str:
    template = personality.templates.get(key, DEFAULT.templates[key])
    return template.format_map(values)


def current_personality() -> Personality:
    return _current.get()


def copy_text(key, **values):
    return render(_current.get(), key, **values)
