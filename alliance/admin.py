"""Private Telegram admin menu and owner-only role changes."""

from .core import allowed, require
from .personalities import copy_text
from .registration import admin_menu_row, requests_row
from .roster import SavePlayer, roster_action
from .settings import manage_players_button

PAGE_SIZE = 8


def manage_admins_row():
    return [(copy_text("admin.admins"), "admin:roles")]


def role_options():
    return {
        "member": (copy_text("admin.grant"), "admin"),
        "admin": (copy_text("admin.revoke"), "member"),
    }


async def role_list(tx, owner, role, after):
    players = await tx.rows(
        """SELECT id,name FROM players
           WHERE role=? AND tg>0 AND tg<>? AND id>? ORDER BY id LIMIT ?""",
        role,
        owner["tg"],
        after,
        PAGE_SIZE + 1,
    )
    buttons = [
        [(player["name"], f"admin:review:{role}:{player['id']}")]
        for player in players[:PAGE_SIZE]
    ]
    if len(players) > PAGE_SIZE:
        last = players[PAGE_SIZE - 1]["id"]
        buttons.append([(copy_text("general.more"), f"admin:list:{role}:{last}")])
    buttons.append(manage_admins_row())
    title = role_options()[role][0]
    text = copy_text("admin.choose") if players else copy_text("admin.empty")
    return f"{title}\n\n{text}", buttons


async def handle(tx, actor, msg, text):
    if msg["callback"] and text.startswith("admin:"):
        _, action, *args = text.split(":")
    elif not msg["callback"] and text == "/admin":
        action, args = "menu", []
    else:
        return None

    require(allowed(actor, "manage"), copy_text("errors.admin"))
    owner = actor["tg"] == tx.cfg.owner_telegram_id
    if action == "menu":
        rows = [
            requests_row(),
            [manage_players_button()],
            [(copy_text("admin.group"), "rem:group")],
            [(copy_text("admin.reminders"), "rem:settings")],
            [(copy_text("admin.history"), "rem:history")],
        ]
        if owner:
            rows.append(manage_admins_row())
        return copy_text("admin.title"), rows

    require(owner, copy_text("errors.owner"))
    if action == "roles":
        rows = [
            [(label, f"admin:list:{role}:0")]
            for role, (label, _) in role_options().items()
        ]
        return copy_text("admin.admins"), [*rows, admin_menu_row()]

    require(
        (
            (action in ("list", "review") and len(args) == 2)
            or (action == "confirm" and len(args) == 3)
        )
        and args[0] in role_options(),
        copy_text("errors.admin_stale"),
    )
    role, player_id, *version = args
    player_id = int(player_id)
    if action == "list":
        return await role_list(tx, actor, role, player_id)

    player = await tx.one(
        "SELECT * FROM players WHERE id=? AND role=? AND tg>0 AND tg<>?",
        player_id,
        role,
        actor["tg"],
    )
    require(
        player and (not version or version == [str(player["version"])]),
        copy_text("errors.admin_stale"),
    )

    label, new_role = role_options()[role]
    if action == "review":
        return (
            copy_text(
                "admin.review",
                label=label,
                name=player["name"],
                tg=player["tg"],
                role=role,
                new_role=new_role,
            ),
            [
                [
                    (
                        copy_text("general.confirm"),
                        f"admin:confirm:{role}:{player_id}:{player['version']}",
                    )
                ],
                manage_admins_row(),
            ],
        )

    memberships = await tx.rows(
        "SELECT group_id FROM memberships WHERE player=?", player_id
    )
    await roster_action(
        tx,
        actor,
        SavePlayer(
            kind="player",
            id=player_id,
            version=player["version"],
            name=player["name"],
            role=new_role,
            gender=player["gender"],
            active=bool(player["active"]),
            groups=[row["group_id"] for row in memberships],
        ),
    )
    return copy_text("admin.changed", name=player["name"], new_role=new_role), [
        manage_admins_row()
    ]
