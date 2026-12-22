"""Profile validation and edit receipts shared by chat and the roster."""

import json
import unicodedata

from .core import require
from .personalities import copy_text, recipient, using

GENDERS = ("Male", "Female")
MAX_ALIASES = 5
PROFILE_FIELDS = ("name", "gender", "aliases")


def name_key(value):
    return unicodedata.normalize("NFKC", " ".join(value.split())).casefold()


def clean(text, limit):
    value = " ".join(text.split())
    require(
        1 <= len(value) <= limit and all(c.isprintable() for c in value),
        copy_text("errors.length", limit=limit),
        422,
    )
    return value


def profile_values(player, name, gender, aliases):
    if name != player["name"]:
        name = clean(name, 60)
    require(
        gender == player["gender"] or gender in GENDERS, copy_text("errors.gender"), 422
    )
    aliases = json.loads(player["aliases"]) if aliases is None else aliases
    aliases = [clean(alias, 60) for alias in aliases]
    aliases = [alias for alias in aliases if name_key(alias) != name_key(name)]
    require(
        len(aliases) <= MAX_ALIASES,
        copy_text("errors.alias_limit", limit=MAX_ALIASES),
        422,
    )
    require(
        len({name_key(alias) for alias in aliases}) == len(aliases),
        copy_text("errors.alias_unique"),
        422,
    )
    return dict(name=name, gender=gender, aliases=json.dumps(aliases))


async def record_edit(tx, actor, player, values):
    if all(player[key] == values[key] for key in PROFILE_FIELDS):
        return
    await tx.audit(actor, "profile_updated", player["id"])
    if actor["id"] == player["id"] or player["tg"] <= 0:
        return

    from .chat import access_stamp

    with using(await recipient(tx, player["tg"])):
        message = copy_text("profile.notification")
        if player["role"] != "suspended":
            message += copy_text("profile.review")
    body = dict(
        text=message,
        buttons=[],
        callback=None,
        access=await access_stamp(tx, player["tg"]),
    )
    await tx.run(
        "INSERT INTO deliveries(tg,body) VALUES(?,?)", player["tg"], json.dumps(body)
    )
