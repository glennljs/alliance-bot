import secrets
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .core import Problem, allowed, digest, require
from .history import freeze_due
from .player_profile import profile_values, record_edit
from .registration import review

Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
]
Id = Annotated[int, Field(gt=0, lt=2**53)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SavePlayer(Command):
    kind: Literal["player"]
    id: Id
    version: Id
    name: Label
    role: Literal["pending", "member", "admin", "suspended", "guest"]
    gender: Label
    aliases: list[Label] | None = None
    active: bool
    groups: list[Id] = Field(max_length=100)


class Grouping(Command):
    kind: Literal["grouping"]
    grouping: Literal["gender", "group", "name"]
    version: Id


class Group(Command):
    kind: Literal["group"]
    name: Label


class RemoveGroup(Command):
    kind: Literal["remove_group"]
    id: Id
    name: Label


class Invite(Command):
    kind: Literal["invite"]
    event: Id
    version: Id


class Revoke(Command):
    kind: Literal["revoke"]
    id: Id


class Redeem(Command):
    kind: Literal["redeem"]
    code: Label


def current(row, version):
    require(
        row and row["version"] == version,
        "Record changed. Reopen the latest version.",
        409,
    )


async def invited(tx, p, event):
    return await tx.one(
        "SELECT id FROM invites WHERE event=? AND player=? AND revoked=0",
        event,
        p["id"],
    )


async def roster_action(tx, p, c):
    await freeze_due(tx)
    if isinstance(c, Redeem):
        require(p["role"] in ("pending", "guest"))
        invite = await tx.one(
            """SELECT i.* FROM invites i JOIN events e ON e.id=i.event
            WHERE digest=? AND revoked=0 AND player IS NULL AND cancelled=0""",
            digest(c.code),
        )
        require(
            invite and not await invited(tx, p, invite["event"]),
            "Invitation unavailable",
            409,
        )
        # Keep the revision increasing so old RSVP buttons remain stale.
        await tx.run(
            """UPDATE rsvps SET answer='', arrival='', departure='', remark='',
                     version=version+1 WHERE event=? AND player=?""",
            invite["event"],
            p["id"],
        )
        await tx.run("UPDATE invites SET player=? WHERE id=?", p["id"], invite["id"])
        await tx.run(
            "UPDATE players SET role='guest',version=version+1 WHERE id=?", p["id"]
        )
        await tx.audit(p, c.kind, invite["id"])
        return {"event": invite["event"]}
    require(allowed(p, "manage"))
    result = {}
    if isinstance(c, SavePlayer):
        target = await tx.one("SELECT * FROM players WHERE id=?", c.id)
        current(target, c.version)
        approving = (
            c.role in ("member", "admin")
            and target["role"] not in ("member", "admin")
            and (target["registration_required"] or target["role"] == "pending")
        )
        if target["role"] != c.role:
            require(
                target["tg"] != tx.cfg.owner_telegram_id
                and c.role not in ("pending", "guest")
            )
            if "admin" in (target["role"], c.role):
                require(p["tg"] == tx.cfg.owner_telegram_id)
            if target["role"] == "guest" and not approving:
                await tx.run("UPDATE invites SET revoked=1 WHERE player=?", c.id)
        groups = {g["id"] for g in await tx.rows("SELECT id FROM groups")}
        require(set(c.groups) <= groups, "Groups changed", 409)
        if approving:
            require(
                c.role == "member",
                "Approve the registration before granting admin access.",
                409,
            )
            await review(tx, p, c.id, None, "approved")
            target = await tx.one("SELECT * FROM players WHERE id=?", c.id)
            values = target
        else:
            values = profile_values(target, c.name, c.gender, c.aliases)
        await tx.run(
            "UPDATE players SET name=?,gender=?,aliases=?,role=?,active=?,version=version+? WHERE id=?",
            values["name"],
            values["gender"],
            values["aliases"],
            c.role,
            c.active,
            int(not approving),
            c.id,
        )
        await tx.run("DELETE FROM memberships WHERE player=?", c.id)
        for gid in set(c.groups):
            await tx.run("INSERT INTO memberships VALUES(?,?)", c.id, gid)
        if not approving:
            await record_edit(tx, p, target, values)
        subject = c.id
    elif isinstance(c, Grouping):
        subject = 1
        result_row = await tx.run(
            "UPDATE settings SET grouping=?,version=version+1 WHERE id=1 AND version=?",
            c.grouping,
            c.version,
        )
        require(result_row.rowcount, "Settings changed", 409)
    elif isinstance(c, Group):
        subject = (await tx.run("INSERT INTO groups(name) VALUES(?)", c.name)).lastrowid
    elif isinstance(c, RemoveGroup):
        await tx.run(
            "UPDATE players SET version=version+1 WHERE id IN (SELECT player FROM memberships WHERE group_id=?)",
            c.id,
        )
        require(
            (
                await tx.run("DELETE FROM groups WHERE id=? AND name=?", c.id, c.name)
            ).rowcount,
            "Groups changed",
            409,
        )
        subject = c.id
    elif isinstance(c, Invite):
        event = await tx.one("SELECT * FROM events WHERE id=?", c.event)
        current(event, c.version)
        require(not event["cancelled"])
        code = secrets.token_urlsafe(24)
        subject = (
            await tx.run(
                "INSERT INTO invites(event,digest) VALUES(?,?)", c.event, digest(code)
            )
        ).lastrowid
        result = {"code": code, "invite": subject}
    elif isinstance(c, Revoke):
        require(
            (
                await tx.run(
                    "UPDATE invites SET revoked=1 WHERE id=? AND revoked=0", c.id
                )
            ).rowcount,
            "Invitation unavailable",
            409,
        )
        subject = c.id
    else:
        raise Problem("Unknown operation")
    await tx.audit(p, c.kind, subject)
    return result
