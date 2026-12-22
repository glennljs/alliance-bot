"""Private profile editing for members and team admins."""

import json

from .core import allowed, require
from .history import freeze_due
from .personalities import PERSONALITIES, copy_text, recipient, using
from .player_profile import (
    GENDERS,
    MAX_ALIASES,
    clean,
    name_key,
    profile_values,
    record_edit,
)
from .registration import admin_menu_row, flow, profile, save_flow

PROMPT_HEADER = "Alliance profile prompt\n"


def manage_players_button():
    return (copy_text("admin.players"), "profile:search")


ELIGIBLE = (
    "(role IN ('member','admin') OR (role='suspended' AND registration_required=0))"
)


PROMPTS = {"search": "profile.search", "name": "profile.name", "alias": "profile.alias"}


def choices(selected, prefix):
    return [
        [(("✓ " if style.id == selected.id else "") + style.label, prefix + style.id)]
        for style in PERSONALITIES.values()
    ]


async def select_personality(tx, actor, identifier):
    require(identifier in PERSONALITIES, copy_text("errors.personality"))
    await tx.run(
        """INSERT INTO player_preferences(player,personality) VALUES(?,?)
           ON CONFLICT(player) DO UPDATE SET personality=excluded.personality""",
        actor["id"],
        identifier,
    )
    return PERSONALITIES[identifier]


async def show(tx, actor, step, data, *, heading=None):
    token = await save_flow(tx, actor, f"profile:{step}", data)
    if step in PROMPTS:
        return (
            PROMPT_HEADER + copy_text(PROMPTS[step]) + copy_text("general.cancel_hint"),
            [],
            {"prompt": token},
        )

    def button(label, action, value=None):
        callback = f"profile:{action}:{token}"
        return label, callback if value is None else f"{callback}:{value}"

    if step == "results":
        rows = [[button(label, "open", i)] for i, label in enumerate(data["labels"])]
        return (
            heading,
            [*rows, [manage_players_button()], admin_menu_row()],
            {"guided": token},
        )

    draft = data["draft"]
    back = [button(copy_text("general.back"), "edit")]
    if step == "personality":
        rows = choices(await recipient(tx, actor["tg"]), f"profile:choose:{token}:")
        return copy_text("profile.choose_personality"), [*rows, back], {"guided": token}
    if step == "gender":
        return (
            copy_text("profile.gender"),
            [
                [
                    button(copy_text("profile." + g.lower()), "select", g)
                    for g in GENDERS
                ],
                back,
            ],
            {"guided": token},
        )
    if step == "remove":
        rows = [[button(alias, "drop", i)] for i, alias in enumerate(draft["aliases"])]
        return copy_text("profile.remove"), [*rows, back], {"guided": token}

    summary = profile(draft["name"], draft["aliases"], draft["gender"])
    if data["admin"]:
        summary += copy_text("profile.telegram", tg=data["tg"])

    rows = [
        [
            button(copy_text("profile.edit_name"), "name"),
            button(copy_text("profile.change_gender"), "gender"),
        ]
    ]
    aliases = []
    if len(draft["aliases"]) < MAX_ALIASES:
        aliases.append(button(copy_text("profile.add_alias"), "alias"))
    if draft["aliases"]:
        aliases.append(button(copy_text("profile.remove_alias"), "remove"))
    if aliases:
        rows.append(aliases)
    if not data["admin"]:
        rows.append([button(copy_text("profile.personality"), "personality")])
    if draft != data["before"]:
        title = copy_text("profile.unsaved")
        rows.append([button(copy_text("profile.save"), "confirm")])
    else:
        title = (
            copy_text("profile.saved_player")
            if data["admin"]
            else copy_text("profile.saved")
        )
    rows.append([button(copy_text("general.cancel"), "cancel")])
    if heading:
        title = heading + "\n\n" + title
    return title + "\n\n" + summary, rows, {"guided": token}


async def start(tx, actor, player, *, admin):
    current = dict(
        name=player["name"],
        gender=player["gender"],
        aliases=json.loads(player["aliases"]),
    )
    return await show(
        tx,
        actor,
        "edit",
        dict(
            player=player["id"],
            tg=player["tg"],
            version=player["version"],
            admin=admin,
            before=current,
            draft=current,
        ),
    )


async def find_players(tx, actor, text):
    key = name_key(clean(text, 60))
    players = await tx.rows(
        f"SELECT id,tg,name,aliases FROM players WHERE {ELIGIBLE} ORDER BY name,id"
    )
    matches = [
        p
        for p in players
        if (
            key == str(p["tg"])
            if key.isdecimal()
            else any(
                key in name_key(label)
                for label in [p["name"], *json.loads(p["aliases"])]
            )
        )
    ]
    heading = (
        copy_text("profile.select") if matches else copy_text("profile.no_matches")
    )
    if len(matches) > 8:
        heading += copy_text("profile.refine")
    matches = matches[:8]
    return await show(
        tx,
        actor,
        "results",
        dict(
            admin=True,
            players=[p["id"] for p in matches],
            labels=[f"{p['name']} · {p['tg']}" for p in matches],
        ),
        heading=heading,
    )


async def confirm(tx, actor, data):
    player = await tx.one(
        f"SELECT * FROM players WHERE id=? AND {ELIGIBLE}", data["player"]
    )
    require(
        player and player["version"] == data["version"],
        copy_text("errors.profile_changed"),
        409,
    )
    require(data["admin"] or player["id"] == actor["id"])
    values = profile_values(player, **data["draft"])
    await freeze_due(tx)
    await tx.run(
        "UPDATE players SET name=?,gender=?,aliases=?,version=version+1 WHERE id=?",
        values["name"],
        values["gender"],
        values["aliases"],
        player["id"],
    )
    await record_edit(tx, actor, player, values)
    await tx.run("DELETE FROM guided_flows WHERE player=?", actor["id"])
    summary = profile(values["name"], json.loads(values["aliases"]), values["gender"])
    if data["admin"]:
        return copy_text("admin.profile_saved", summary=summary, tg=player["tg"]), [
            [manage_players_button()],
            admin_menu_row(),
        ]
    return copy_text("profile.updated", summary=summary), []


async def handle(tx, actor, msg, text):
    if (not msg["callback"] and text == "/personality") or (
        msg["callback"] and text.startswith("personality:")
    ):
        require(allowed(actor, "reply"), copy_text("errors.personality_access"))
        if not msg["callback"]:
            return copy_text("profile.choose_personality"), choices(
                await recipient(tx, actor["tg"]), "personality:"
            )
        style = await select_personality(tx, actor, text.split(":", 1)[1])
        with using(style):
            return copy_text("profile.personality_saved", label=style.label), []
    callback = msg["callback"] and text.startswith("profile:")
    reply = msg.get("profile_reply") and not text.startswith("/")
    command = not msg["callback"] and text in ("/settings", "/cancel")
    if not (callback or reply or command):
        return None
    if command and text == "/settings":
        require(
            allowed(actor, "team"),
            copy_text("errors.members_only"),
        )
        return await start(tx, actor, actor, admin=False)
    if callback and text == "profile:search":
        require(allowed(actor, "manage"), copy_text("errors.manage_players"))
        return await show(tx, actor, "search", dict(admin=True))

    current = await flow(tx, actor)
    if not current or not current["step"].startswith("profile:"):
        if command:
            return None
        require(False, copy_text("errors.profile_stale"), 409)
    step = current["step"].removeprefix("profile:")
    data = current["data"]
    discard = (
        copy_text("profile.discarded"),
        [[manage_players_button()], admin_menu_row()] if data["admin"] else [],
    )
    if command:
        await tx.run("DELETE FROM guided_flows WHERE player=?", actor["id"])
        return discard
    capability = "manage" if data["admin"] else "team"
    require(
        allowed(actor, capability),
        copy_text("errors.profile_access"),
    )
    if reply:
        require(
            current["prompt_message"] == msg["guided_reply"] and step in PROMPTS,
            copy_text("errors.profile_stale"),
            409,
        )
        if step == "search":
            return await find_players(tx, actor, text)
        value = clean(text, 60)
        draft = data["draft"]
        if step == "name":
            draft["name"] = value
            draft["aliases"] = [
                a for a in draft["aliases"] if name_key(a) != name_key(value)
            ]
        else:
            require(
                name_key(value)
                not in {name_key(a) for a in [draft["name"], *draft["aliases"]]},
                copy_text("errors.duplicate_alias"),
            )
            draft["aliases"].append(value)
        return await show(tx, actor, "edit", data)

    _, action, token, *args = text.split(":")
    require(token == current["token"], copy_text("errors.profile_stale"), 409)
    if action in ("personality", "choose"):
        require(
            not data["admin"] and data["player"] == actor["id"],
            copy_text("errors.profile_stale"),
        )
        if action == "personality":
            require(step == "edit" and not args, copy_text("errors.profile_stale"))
            return await show(tx, actor, "personality", data)
        require(
            step == "personality" and len(args) == 1, copy_text("errors.profile_stale")
        )
        style = await select_personality(tx, actor, args[0])
        with using(style):
            return await show(
                tx,
                actor,
                "edit",
                data,
                heading=copy_text("profile.personality_saved", label=style.label),
            )
    if step == "results":
        require(
            action == "open" and len(args) == 1 and args[0].isdecimal(),
            copy_text("errors.profile_stale"),
            409,
        )
        index = int(args[0])
        require(index < len(data["players"]), copy_text("errors.profile_stale"), 409)
        player = await tx.one(
            f"SELECT * FROM players WHERE id=? AND {ELIGIBLE}", data["players"][index]
        )
        require(player, copy_text("errors.profile_stale"), 409)
        return await start(tx, actor, player, admin=True)
    if action == "confirm":
        require(
            step in ("edit", "review") and not args,
            copy_text("errors.profile_stale"),
            409,
        )
        require(data["draft"] != data["before"], copy_text("errors.no_changes"))
        return await confirm(tx, actor, data)
    if action == "review":
        # Preview buttons already sent in chat reopen the draft with the new Save button.
        require(step == "edit" and not args, copy_text("errors.profile_stale"), 409)
        return await show(tx, actor, "edit", data)
    if action == "cancel":
        await tx.run("DELETE FROM guided_flows WHERE player=?", actor["id"])
        return discard
    draft = data["draft"]
    if action == "select":
        require(
            step == "gender" and len(args) == 1 and args[0] in GENDERS,
            copy_text("errors.gender"),
            422,
        )
        draft["gender"] = args[0]
    elif action == "drop":
        require(
            step == "remove" and len(args) == 1 and args[0].isdecimal(),
            copy_text("errors.profile_stale"),
            409,
        )
        index = int(args[0])
        require(index < len(draft["aliases"]), copy_text("errors.profile_stale"), 409)
        draft["aliases"].pop(index)
    else:
        require(
            not args
            and (
                action == "edit"
                or (step == "edit" and action in ("name", "gender", "alias", "remove"))
            ),
            copy_text("errors.profile_stale"),
            409,
        )
        if action == "alias":
            require(
                len(draft["aliases"]) < MAX_ALIASES,
                copy_text("errors.alias_limit", limit=MAX_ALIASES),
            )
        return await show(tx, actor, action, data)
    return await show(tx, actor, "edit", data)
