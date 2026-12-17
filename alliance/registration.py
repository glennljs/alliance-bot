"""Guided Telegram registration and versioned admin review."""

import json
import secrets

from .core import Problem, allowed, require
from .history import freeze_due
from .player_profile import GENDERS, MAX_ALIASES, clean, name_key

PROMPT_HEADER = "Alliance registration prompt\n"
RSVP_REMARK_STEP = "rsvp:remark"
STALE = "This registration changed. Open /admin to review the latest submission."
NOT_SUBMITTED = "This player needs to submit a registration in chat first."
APPLICANT_ROLES = ("pending", "guest")
BACK = [("Registration requests", "reg:queue:0")]
ADMIN_MENU = [("Back to admin menu", "admin:menu")]
PAGE_SIZE = 8
GENDER_REQUIRED = "Choose Male or Female before submitting."
MISSING_GENDER = "The applicant needs to choose Male or Female and resubmit."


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
        NOT_SUBMITTED if version is None else STALE,
        409,
    )
    require(
        row["role"] in APPLICANT_ROLES
        and (version is None or row["version"] == version),
        STALE,
        409,
    )
    if decision == "approved":
        require(row["gender"] in GENDERS, MISSING_GENDER, 409)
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
    message = {
        "approved": "Your Alliance registration was approved. Open /events to RSVP, or tap Alliance for the attendance matrix.",
        "changes": "An admin asked you to update your Alliance registration.\n\n"
        + note
        + "\n\nUse /register to make the changes.",
        "declined": "Your Alliance registration was declined. Contact a team admin if you have questions.",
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
    return (
        f"Display name: {name}\nGender: {gender or 'Not selected'}\n"
        f"Aliases: {', '.join(aliases) if aliases else 'None'}"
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
            "name": "Reply with your full name as you’d like it to appear on the roster.",
            "alias": "Reply with one name teammates use for you.",
            "note": "Reply with the changes the applicant should make. You’ll review the note before sending it.",
        }[step]
        return PROMPT_HEADER + prompt + "\nUse /cancel to exit.", [], {"prompt": token}

    def button(label, action):
        return label, f"reg:{action}:{token}"

    if step == "note_preview":
        return (
            "Review your note\n\n" + data["note"],
            [
                [button("Send request", "sendnote")],
                [("Back", f"reg:view:{data['player']}")],
            ],
            {"guided": token},
        )
    if step == "gender":
        return (
            "Select your gender.",
            [
                [(gender, f"reg:selectgender:{token}:{gender}") for gender in GENDERS],
                [button("Edit name", "name")],
            ],
            {"guided": token},
        )
    rows = [
        [button("Submit for approval", "submit"), button("Edit name", "name")],
        [button("Change gender", "gender")],
    ]
    if len(data["aliases"]) < MAX_ALIASES:
        rows.append([button("Add alias", "alias")])
    if data["aliases"]:
        rows.append([button("Clear aliases", "clear")])
    return (
        profile(data["name"], data["aliases"], data.get("gender"))
        + "\n\n"
        + "Approved teammates can use your aliases to look you up in chat. Aliases are optional.",
        rows,
        {"guided": token},
    )


async def status(tx, p):
    row = await request(tx, p["id"])
    current = await flow(tx, p)
    if row and row["status"] == "declined":
        return (
            "Your Alliance registration was declined. Contact a team admin if you have questions.",
            [],
        )
    if row and row["status"] == "submitted":
        text = (
            "Your registration is waiting for a team admin to approve it."
            if row["gender"] in GENDERS
            else "Choose Male or Female and resubmit your registration for approval."
        )
        label = "Edit registration"
    elif row and row["status"] == "changes":
        text = "An admin asked you to update your registration.\n\n" + row["note"]
        label = "Edit registration"
    else:
        text = "Register to join Alliance. If you’re attending one event as a guest, use /join CODE."
        label = "Register"
    if current and current["step"] != RSVP_REMARK_STEP:
        label = "Continue registration"
    return text, [[(label, "reg:open")]]


async def submit(tx, p, data):
    row = await request(tx, p["id"])
    require(
        not row or row["status"] in ("submitted", "changes"),
        "This registration is closed.",
        409,
    )
    require(
        (row or data.get("name_entered")) and name_key(data["name"]),
        "Enter your full name before submitting. Use /register to continue.",
        422,
    )
    require(data.get("gender") in GENDERS, GENDER_REQUIRED, 422)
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
    require(
        p["role"] in APPLICANT_ROLES, "Your account already has access or is suspended."
    )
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
        "That button is out of date. Use /register to continue.",
    )
    data = current["data"]
    if action == "selectgender":
        require(
            current["step"] == "gender" and len(args) == 2 and args[1] in GENDERS,
            GENDER_REQUIRED,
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
        buttons.append([("More", f"reg:queue:{rows[PAGE_SIZE - 1]['player']}")])
    if after:
        buttons.append([("Back to first page", "reg:queue:0")])
    buttons.append(ADMIN_MENU)
    return (
        "Select a registration to review." if rows else "No registrations to review."
    ), buttons


async def admin_action(tx, p, action, args):
    require(allowed(p, "manage"), "The admin menu is only available to team admins.")
    require(len(args) == (1 if action in ("queue", "view") else 2), STALE)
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
        STALE,
    )
    suffix = f":{player}:{row['version']}"
    text = (
        profile(row["name"], json.loads(row["aliases"]), row["gender"])
        + f"\nTelegram ID: {row['tg']}"
    )
    if action != "view" and args[1] != str(row["version"]):
        text = (
            "This registration changed. Review the latest submission below.\n\n" + text
        )
        action = "view"
    if action == "view":
        actions = [("Request changes", "reg:changes" + suffix)]
        if row["gender"] in GENDERS:
            actions.insert(0, ("Approve", "reg:approve" + suffix))
        else:
            text += "\n\n" + MISSING_GENDER
        return text, [
            actions,
            [("Decline", "reg:decline" + suffix)],
            BACK,
        ]
    if action == "changes":
        return await show_draft(
            tx, p, "note", dict(player=player, version=row["version"])
        )
    if action == "decline":
        return "Decline this registration?\n\n" + text, [
            [
                ("Confirm decline", "reg:declined" + suffix),
                ("Back", f"reg:view:{player}"),
            ],
        ]
    decision = "approved" if action == "approve" else "declined"
    await review(tx, p, player, row["version"], decision)
    return f"{'Approved' if decision == 'approved' else 'Declined'} {row['name']}.", [
        BACK
    ]


async def answer_prompt(tx, p, msg):
    current = await flow(tx, p)
    require(
        current and current["prompt_message"] == msg["guided_reply"],
        "That prompt is out of date. Use /register or /admin to open the current flow.",
    )
    step, data = current["step"], current["data"]
    if step == "note":
        require(allowed(p, "manage"))
        row = await request(tx, data["player"])
        if not row or row["status"] != "submitted" or row["version"] != data["version"]:
            await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
            return STALE, [BACK]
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
            "That name is already on your registration. Reply to the same prompt with a different alias.",
        )
        data["aliases"].append(value)
    return await show_draft(tx, p, "preview", data)


async def send_note(tx, p, args):
    require(allowed(p, "manage"))
    current = await flow(tx, p)
    require(
        current and current["step"] == "note_preview" and args == [current["token"]],
        "That note is out of date. Open /admin to review the request.",
    )
    data = current["data"]
    await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
    try:
        await review(tx, p, data["player"], data["version"], "changes", data["note"])
    except Problem as exc:
        if str(exc) != STALE:
            raise
        return STALE, [BACK]
    return "I sent your request for changes.", [BACK]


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
            return "Closed this setup. Use /register or /admin to start again.", []
        return "There’s no guided setup to close.", []
    if text == "/register":
        if p["role"] in APPLICANT_ROLES:
            return await status(tx, p)
        return "Your account already has access." if allowed(
            p, "team"
        ) else "Please contact a team admin.", []
    if msg.get("guided_reply") and not text.startswith("/"):
        return await answer_prompt(tx, p, msg)
    if p["role"] == "pending":
        return await status(tx, p)
    return None
