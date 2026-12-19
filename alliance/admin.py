"""Private Telegram admin menu and owner-only role changes."""

from .core import allowed, require
from .registration import ADMIN_MENU
from .registration import BACK as REGISTRATION_REQUESTS
from .roster import SavePlayer, roster_action
from .settings import MANAGE_PLAYERS

MANAGE_ADMINS = [("Manage admins", "admin:roles")]
PAGE_SIZE = 8
STALE = (
    "This player’s details changed. Reopen Manage admins to review the current role."
)
ROLE_OPTIONS = {
    "member": ("Grant admin access", "admin"),
    "admin": ("Remove admin access", "member"),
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
        buttons.append([("More", f"admin:list:{role}:{last}")])
    buttons.append(MANAGE_ADMINS)
    title = ROLE_OPTIONS[role][0]
    text = "Choose a player." if players else "No eligible players."
    return f"{title}\n\n{text}", buttons


async def handle(tx, actor, msg, text):
    if msg["callback"] and text.startswith("admin:"):
        _, action, *args = text.split(":")
    elif not msg["callback"] and text == "/admin":
        action, args = "menu", []
    else:
        return None

    require(
        allowed(actor, "manage"), "The admin menu is only available to team admins."
    )
    owner = actor["tg"] == tx.cfg.owner_telegram_id
    if action == "menu":
        rows = [
            REGISTRATION_REQUESTS, [MANAGE_PLAYERS],
            [("Announcement group", "rem:group")],
            [("Reminder settings", "rem:settings")],
            [("Reminder history", "rem:history")],
        ]
        if owner:
            rows.append(MANAGE_ADMINS)
        return "Alliance admin", rows

    require(owner, "Only the configured owner can manage admin access.")
    if action == "roles":
        rows = [
            [(label, f"admin:list:{role}:0")]
            for role, (label, _) in ROLE_OPTIONS.items()
        ]
        return "Manage admins", [*rows, ADMIN_MENU]

    require(
        (
            (action in ("list", "review") and len(args) == 2)
            or (action == "confirm" and len(args) == 3)
        )
        and args[0] in ROLE_OPTIONS,
        STALE,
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
    require(player and (not version or version == [str(player["version"])]), STALE)

    label, new_role = ROLE_OPTIONS[role]
    if action == "review":
        return (
            f"{label} for {player['name']}?\nTelegram ID: {player['tg']}\n"
            f"Role: {role} → {new_role}",
            [
                [("Confirm", f"admin:confirm:{role}:{player_id}:{player['version']}")],
                MANAGE_ADMINS,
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
    return f"{player['name']} is now a team {new_role}.", [MANAGE_ADMINS]
