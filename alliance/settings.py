"""Private profile editing for members and team admins."""

import json

from .core import allowed, require
from .history import freeze_due
from .player_profile import (
    GENDERS,
    MAX_ALIASES,
    clean,
    name_key,
    profile_values,
    record_edit,
)
from .registration import ADMIN_MENU, flow, profile, save_flow

PROMPT_HEADER = "Alliance profile prompt\n"
MANAGE_PLAYERS = ("Manage players", "profile:search")
STALE = "This profile changed or the button expired. Reopen /settings or /admin."
ELIGIBLE = (
    "(role IN ('member','admin') OR (role='suspended' AND registration_required=0))"
)
PROMPTS = {
    "search": "Reply with a name, alias, or numeric Telegram ID.",
    "name": "Reply with the new display name.",
    "alias": "Reply with an alias to add.",
}


async def show(tx, actor, step, data, *, heading=None):
    token = await save_flow(tx, actor, f"profile:{step}", data)
    if step in PROMPTS:
        return (
            PROMPT_HEADER + PROMPTS[step] + "\nUse /cancel to exit.",
            [],
            {"prompt": token},
        )

    def button(label, action, value=None):
        callback = f"profile:{action}:{token}"
        return label, callback if value is None else f"{callback}:{value}"

    if step == "results":
        rows = [[button(label, "open", i)] for i, label in enumerate(data["labels"])]
        return heading, [*rows, [MANAGE_PLAYERS], ADMIN_MENU], {"guided": token}

    draft = data["draft"]
    back = [button("Back", "edit")]
    if step == "gender":
        return (
            "Select a gender.",
            [[button(g, "select", g) for g in GENDERS], back],
            {"guided": token},
        )
    if step == "remove":
        rows = [[button(alias, "drop", i)] for i, alias in enumerate(draft["aliases"])]
        return "Choose the alias to remove.", [*rows, back], {"guided": token}

    summary = profile(draft["name"], draft["aliases"], draft["gender"])
    if data["admin"]:
        summary += f"\nTelegram ID: {data['tg']}"

    rows = [[button("Edit name", "name"), button("Change gender", "gender")]]
    aliases = []
    if len(draft["aliases"]) < MAX_ALIASES:
        aliases.append(button("Add alias", "alias"))
    if draft["aliases"]:
        aliases.append(button("Remove alias", "remove"))
    if aliases:
        rows.append(aliases)
    if draft != data["before"]:
        title = "Profile draft · Unsaved changes"
        rows.append([button("Save changes", "confirm")])
    else:
        title = "Saved player profile" if data["admin"] else "Your saved profile"
    rows.append([button("Cancel", "cancel")])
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
    heading = "Select a player." if matches else "No matching players."
    if len(matches) > 8:
        heading += " Refine the search or use a Telegram ID for more specific results."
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
        "Save failed because the profile changed. Reopen /settings or /admin.",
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
        return f"Player profile saved.\n\n{summary}\nTelegram ID: {player['tg']}", [
            [MANAGE_PLAYERS],
            ADMIN_MENU,
        ]
    return f"Your profile was saved.\n\n{summary}", []


async def handle(tx, actor, msg, text):
    callback = msg["callback"] and text.startswith("profile:")
    reply = msg.get("profile_reply") and not text.startswith("/")
    command = not msg["callback"] and text in ("/settings", "/cancel")
    if not (callback or reply or command):
        return None
    if command and text == "/settings":
        require(
            allowed(actor, "team"),
            "Profile settings are available to approved team members.",
        )
        return await start(tx, actor, actor, admin=False)
    if callback and text == MANAGE_PLAYERS[1]:
        require(allowed(actor, "manage"), "Only team admins can manage players.")
        return await show(tx, actor, "search", dict(admin=True))

    current = await flow(tx, actor)
    if not current or not current["step"].startswith("profile:"):
        if command:
            return None
        require(False, STALE, 409)
    step = current["step"].removeprefix("profile:")
    data = current["data"]
    discard = (
        "Profile draft discarded.",
        [[MANAGE_PLAYERS], ADMIN_MENU] if data["admin"] else [],
    )
    if command:
        await tx.run("DELETE FROM guided_flows WHERE player=?", actor["id"])
        return discard
    capability = "manage" if data["admin"] else "team"
    require(
        allowed(actor, capability),
        "You no longer have permission to edit this profile.",
    )
    if reply:
        require(
            current["prompt_message"] == msg["guided_reply"] and step in PROMPTS,
            STALE,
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
                "That name is already on the profile. Try another alias.",
            )
            draft["aliases"].append(value)
        return await show(tx, actor, "edit", data)

    _, action, token, *args = text.split(":")
    require(token == current["token"], STALE, 409)
    if step == "results":
        require(action == "open" and len(args) == 1 and args[0].isdecimal(), STALE, 409)
        index = int(args[0])
        require(index < len(data["players"]), STALE, 409)
        player = await tx.one(
            f"SELECT * FROM players WHERE id=? AND {ELIGIBLE}", data["players"][index]
        )
        require(player, STALE, 409)
        return await start(tx, actor, player, admin=True)
    if action == "confirm":
        require(step in ("edit", "review") and not args, STALE, 409)
        require(
            data["draft"] != data["before"], "There are no profile changes to save."
        )
        return await confirm(tx, actor, data)
    if action == "review":
        # Preview buttons already sent in chat reopen the draft with the new Save button.
        require(step == "edit" and not args, STALE, 409)
        return await show(tx, actor, "edit", data)
    if action == "cancel":
        await tx.run("DELETE FROM guided_flows WHERE player=?", actor["id"])
        return discard
    draft = data["draft"]
    if action == "select":
        require(
            step == "gender" and len(args) == 1 and args[0] in GENDERS,
            "Choose Male or Female.",
            422,
        )
        draft["gender"] = args[0]
    elif action == "drop":
        require(step == "remove" and len(args) == 1 and args[0].isdecimal(), STALE, 409)
        index = int(args[0])
        require(index < len(draft["aliases"]), STALE, 409)
        draft["aliases"].pop(index)
    else:
        require(
            not args
            and (
                action == "edit"
                or (step == "edit" and action in ("name", "gender", "alias", "remove"))
            ),
            STALE,
            409,
        )
        if action == "alias":
            require(
                len(draft["aliases"]) < MAX_ALIASES, f"Use up to {MAX_ALIASES} aliases."
            )
        return await show(tx, actor, action, data)
    return await show(tx, actor, "edit", data)
