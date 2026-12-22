"""Guided Telegram registration and versioned admin review."""

import json
import secrets

from .core import Problem, allowed, require
from .history import freeze_due
from .personalities import copy_text, recipient, using
from .player_profile import GENDERS, MAX_ALIASES, clean, name_key

PROMPT_HEADER = "Alliance registration prompt\n"
RSVP_REMARK_STEP = "rsvp:remark"
APPLICANT_ROLES = ("pending", "guest")
PAGE_SIZE = 8


def requests_row():
    return [(copy_text("admin.requests"), "reg:queue:0")]


def admin_menu_row():
    return [(copy_text("admin.back"), "admin:menu")]


async def request(tx, player):
    return await tx.one("SELECT * FROM registrations WHERE player=?", player)


async def review(tx, admin, player, version, decision, note=""):
    from .chat import access_stamp

    require(allowed(admin, "manage"))
    row = await tx.one(
        """SELECT p.tg,p.role,r.name,r.gender,r.aliases,r.status,r.version FROM players p
           JOIN registrations r ON r.player=p.id WHERE p.id=?""",
        player,
    )
    require(
        row and row["status"] == "submitted",
        copy_text("errors.not_submitted")
        if version is None
        else copy_text("errors.registration_stale"),
        409,
    )
    require(
        row["role"] in APPLICANT_ROLES
        and (version is None or row["version"] == version),
        copy_text("errors.registration_stale"),
        409,
    )
    if decision == "approved":
        require(row["gender"] in GENDERS, copy_text("errors.missing_gender"), 409)
        await freeze_due(tx)
        await tx.run(
            """UPDATE players SET role='member',name=?,gender=?,aliases=?,registration_required=0,
               version=version+1 WHERE id=?""",
            row["name"],
            row["gender"],
            row["aliases"],
            player,
        )
        if row["role"] == "guest":
            await tx.run("UPDATE invites SET revoked=1 WHERE player=?", player)
    await tx.run(
        "UPDATE registrations SET status=?,note=?,version=version+1 WHERE player=?",
        decision,
        note,
        player,
    )
    await tx.run("DELETE FROM guided_flows WHERE player=?", player)
    await tx.audit(admin, f"registration_{decision}", player)
    with using(await recipient(tx, row["tg"])):
        message = {
            "approved": copy_text("registration.approved"),
            "changes": copy_text("registration.changes")
            + note
            + copy_text("registration.changes_hint"),
            "declined": copy_text("registration.declined"),
        }[decision]
    body = dict(
        text=message,
        buttons=[],
        callback=None,
        access=await access_stamp(tx, row["tg"]),
        registration=dict(player=player, version=row["version"] + 1),
    )
    await tx.run(
        "INSERT INTO deliveries(tg,body) VALUES(?,?)", row["tg"], json.dumps(body)
    )


async def flow(tx, p):
    row = await tx.one("SELECT * FROM guided_flows WHERE player=?", p["id"])
    if row:
        row["data"] = json.loads(row["data"])
    return row


def profile(name, aliases, gender):
    return copy_text(
        "profile.summary",
        name=name,
        gender=gender or copy_text("profile.no_gender"),
        aliases=", ".join(aliases) if aliases else copy_text("general.none"),
    )


async def save_flow(tx, p, step, data):
    token = secrets.token_urlsafe(12)
    await tx.run(
        """INSERT INTO guided_flows(player,token,step,data) VALUES(?,?,?,?)
           ON CONFLICT(player) DO UPDATE SET token=excluded.token,step=excluded.step,
           data=excluded.data,prompt_message=NULL,menu_message=NULL""",
        p["id"],
        token,
        step,
        json.dumps(data),
    )
    return token


async def show_draft(tx, p, step, data):
    if step == "preview":
        if not data.get("name_entered"):
            step = "name"
        elif data.get("gender") not in GENDERS:
            step = "gender"
    token = await save_flow(tx, p, step, data)
    if step in ("name", "alias", "note"):
        prompt = {
            "name": copy_text("registration.name"),
            "alias": copy_text("registration.alias"),
            "note": copy_text("registration.note"),
        }[step]
        return (
            PROMPT_HEADER + prompt + copy_text("general.cancel_hint"),
            [],
            {"prompt": token},
        )

    def button(label, action):
        return label, f"reg:{action}:{token}"

    if step == "note_preview":
        return (
            copy_text("registration.review_note") + data["note"],
            [
                [button(copy_text("registration.send"), "sendnote")],
                [(copy_text("general.back"), f"reg:view:{data['player']}")],
            ],
            {"guided": token},
        )
    if step == "gender":
        return (
            copy_text("registration.gender"),
            [
                [
                    (
                        copy_text("profile." + gender.lower()),
                        f"reg:selectgender:{token}:{gender}",
                    )
                    for gender in GENDERS
                ],
                [button(copy_text("profile.edit_name"), "name")],
            ],
            {"guided": token},
        )
    rows = [
        [
            button(copy_text("registration.submit"), "submit"),
            button(copy_text("profile.edit_name"), "name"),
        ],
        [button(copy_text("profile.change_gender"), "gender")],
    ]
    if len(data["aliases"]) < MAX_ALIASES:
        rows.append([button(copy_text("profile.add_alias"), "alias")])
    if data["aliases"]:
        rows.append([button(copy_text("registration.clear_aliases"), "clear")])
    return (
        profile(data["name"], data["aliases"], data.get("gender"))
        + "\n\n"
        + copy_text("registration.alias_hint"),
        rows,
        {"guided": token},
    )


async def status(tx, p):
    row = await request(tx, p["id"])
    current = await flow(tx, p)
    if row and row["status"] == "declined":
        return (
            copy_text("registration.declined"),
            [],
        )
    if row and row["status"] == "submitted":
        text = (
            copy_text("registration.pending")
            if row["gender"] in GENDERS
            else copy_text("registration.resubmit")
        )
        label = copy_text("registration.edit")
    elif row and row["status"] == "changes":
        text = copy_text("registration.requested") + row["note"]
        label = copy_text("registration.edit")
    else:
        text = copy_text("registration.welcome")
        label = copy_text("registration.register")
    if current and current["step"] != RSVP_REMARK_STEP:
        label = copy_text("registration.resume")
    return text, [[(label, "reg:open")]]


async def submit(tx, p, data):
    row = await request(tx, p["id"])
    require(
        not row or row["status"] in ("submitted", "changes"),
        copy_text("errors.closed"),
        409,
    )
    require(
        (row or data.get("name_entered")) and name_key(data["name"]),
        copy_text("errors.name"),
        422,
    )
    require(data.get("gender") in GENDERS, copy_text("errors.gender_required"), 422)
    await tx.run(
        """INSERT INTO registrations(player,name,aliases,gender,status,version)
           VALUES(?,?,?,?,'submitted',1)
           ON CONFLICT(player) DO UPDATE SET name=excluded.name,aliases=excluded.aliases,
           gender=excluded.gender,status='submitted',note='',version=registrations.version+1""",
        p["id"],
        data["name"],
        json.dumps(data["aliases"]),
        data["gender"],
    )
    await tx.run("UPDATE players SET version=version+1 WHERE id=?", p["id"])
    await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
    await tx.audit(p, "registration_submitted", p["id"])
    return await status(tx, p)


async def applicant_action(tx, p, action, args):
    require(p["role"] in APPLICANT_ROLES, copy_text("errors.already_registered"))
    current = await flow(tx, p)
    if current and current["step"] == RSVP_REMARK_STEP:
        current = None
    if action == "open":
        row = await request(tx, p["id"])
        if row and row["status"] == "declined":
            return await status(tx, p)
        if current:
            data = current["data"]
            if row:
                data["name_entered"] = True
            step = current["step"] if data.get("name_entered") else "name"
            return await show_draft(tx, p, step, data)
        data = dict(
            name=row["name"] if row else "",
            name_entered=bool(row),
            aliases=json.loads(row["aliases"]) if row else [],
            gender=row["gender"] if row else None,
        )
        return await show_draft(tx, p, "preview", data)
    require(
        current and args[:1] == [current["token"]],
        copy_text("errors.registration_button"),
    )
    data = current["data"]
    if action == "selectgender":
        require(
            current["step"] == "gender" and len(args) == 2 and args[1] in GENDERS,
            copy_text("errors.gender_required"),
            422,
        )
        data["gender"] = args[1]
        return await show_draft(tx, p, "preview", data)
    require(len(args) == 1)
    if action == "submit":
        require(current["step"] == "preview")
        return await submit(tx, p, data)
    if action == "clear":
        data["aliases"] = []
    if action == "names":
        return await show_draft(tx, p, "name", data)
    step = action if action in ("name", "alias", "gender") else "preview"
    return await show_draft(tx, p, step, data)


async def queue(tx, after):
    rows = await tx.rows(
        """SELECT r.player,r.name FROM registrations r JOIN players p ON p.id=r.player
           WHERE r.status='submitted' AND p.role IN ('pending','guest') AND r.player>?
           ORDER BY r.player LIMIT ?""",
        after,
        PAGE_SIZE + 1,
    )
    buttons = [[(row["name"], f"reg:view:{row['player']}")] for row in rows[:PAGE_SIZE]]
    if len(rows) > PAGE_SIZE:
        buttons.append(
            [(copy_text("general.more"), f"reg:queue:{rows[PAGE_SIZE - 1]['player']}")]
        )
    if after:
        buttons.append([(copy_text("general.first"), "reg:queue:0")])
    buttons.append(admin_menu_row())
    return (
        copy_text("registration.review") if rows else copy_text("registration.empty")
    ), buttons


async def admin_action(tx, p, action, args):
    require(allowed(p, "manage"), copy_text("errors.admin"))
    require(
        len(args) == (1 if action in ("queue", "view") else 2),
        copy_text("errors.registration_stale"),
    )
    player = int(args[0])
    if action in ("queue", "view"):
        await tx.run(
            "DELETE FROM guided_flows WHERE player=? AND step IN ('note','note_preview')",
            p["id"],
        )
    if action == "queue":
        return await queue(tx, player)
    row = await tx.one(
        """SELECT p.tg,p.role,r.* FROM registrations r JOIN players p ON p.id=r.player
           WHERE r.player=?""",
        player,
    )
    require(
        row and row["status"] == "submitted" and row["role"] in APPLICANT_ROLES,
        copy_text("errors.registration_stale"),
    )
    suffix = f":{player}:{row['version']}"
    text = profile(row["name"], json.loads(row["aliases"]), row["gender"]) + copy_text(
        "profile.telegram", tg=row["tg"]
    )
    if action != "view" and args[1] != str(row["version"]):
        text = copy_text("registration.refreshed") + text
        action = "view"
    if action == "view":
        actions = [(copy_text("registration.request_changes"), "reg:changes" + suffix)]
        if row["gender"] in GENDERS:
            actions.insert(
                0, (copy_text("registration.approve"), "reg:approve" + suffix)
            )
        else:
            text += "\n\n" + copy_text("errors.missing_gender")
        return text, [
            actions,
            [(copy_text("registration.decline"), "reg:decline" + suffix)],
            requests_row(),
        ]
    if action == "changes":
        return await show_draft(
            tx, p, "note", dict(player=player, version=row["version"])
        )
    if action == "decline":
        return copy_text("registration.confirm_prompt") + text, [
            [
                (copy_text("registration.confirm_decline"), "reg:declined" + suffix),
                (copy_text("general.back"), f"reg:view:{player}"),
            ],
        ]
    decision = "approved" if action == "approve" else "declined"
    await review(tx, p, player, row["version"], decision)
    key = "registration.accepted" if decision == "approved" else "registration.rejected"
    return copy_text(key, name=row["name"]), [requests_row()]


async def answer_prompt(tx, p, msg):
    current = await flow(tx, p)
    require(
        current and current["prompt_message"] == msg["guided_reply"],
        copy_text("errors.prompt"),
    )
    step, data = current["step"], current["data"]
    if step == "note":
        require(allowed(p, "manage"))
        row = await request(tx, data["player"])
        if not row or row["status"] != "submitted" or row["version"] != data["version"]:
            await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
            return copy_text("errors.registration_stale"), [requests_row()]
        data["note"] = clean(msg["text"], 300)
        return await show_draft(tx, p, "note_preview", data)
    require(p["role"] in APPLICANT_ROLES)
    if step == "name":
        value = clean(
            " ".join(
                word.title() if word.islower() or word.isupper() else word
                for word in msg["text"].split()
            ),
            60,
        )
        data["name"] = value
        data["name_entered"] = True
        data["aliases"] = [
            alias for alias in data["aliases"] if name_key(alias) != name_key(value)
        ]
    else:
        value = clean(msg["text"], 60)
        require(step == "alias" and len(data["aliases"]) < MAX_ALIASES)
        require(
            name_key(value)
            not in {name_key(name) for name in [data["name"], *data["aliases"]]},
            copy_text("errors.registration_alias"),
        )
        data["aliases"].append(value)
    return await show_draft(tx, p, "preview", data)


async def send_note(tx, p, args):
    require(allowed(p, "manage"))
    current = await flow(tx, p)
    require(
        current and current["step"] == "note_preview" and args == [current["token"]],
        copy_text("errors.note"),
    )
    data = current["data"]
    await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
    try:
        await review(tx, p, data["player"], data["version"], "changes", data["note"])
    except Problem as exc:
        if str(exc) != copy_text("errors.registration_stale"):
            raise
        return copy_text("errors.registration_stale"), [requests_row()]
    return copy_text("registration.sent"), [requests_row()]


async def handle(tx, p, msg, text):
    if msg["callback"]:
        if not text.startswith("reg:"):
            return None
        _, action, *args = text.split(":")
        if action in ("queue", "view", "approve", "changes", "decline", "declined"):
            return await admin_action(tx, p, action, args)
        if action == "sendnote":
            return await send_note(tx, p, args)
        require(
            action
            in (
                "open",
                "names",
                "name",
                "alias",
                "clear",
                "submit",
                "gender",
                "selectgender",
            )
        )
        return await applicant_action(tx, p, action, args)
    if text == "/cancel":
        if await flow(tx, p):
            await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
            return copy_text("registration.closed"), []
        return copy_text("registration.no_setup"), []
    if text == "/register":
        if p["role"] in APPLICANT_ROLES:
            return await status(tx, p)
        return copy_text("registration.existing") if allowed(p, "team") else copy_text(
            "general.contact"
        ), []
    if msg.get("guided_reply") and not text.startswith("/"):
        return await answer_prompt(tx, p, msg)
    if p["role"] == "pending":
        return await status(tx, p)
    return None
