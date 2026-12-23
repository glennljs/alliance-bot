"""One preview and audience for manual and conversational announcements."""

from .core import allowed, require

PROMPT = "New announcement\n"
EDIT_PROMPT = "Edit announcement\n"
ACCESS = "Only team admins can send announcements."


def targets(data):
    return {
        p["id"]: p["telegram_id"]
        for p in data["players"]
        if p["role"] in ("admin", "member", "guest") and p["telegram_id"] > 0
    }


def signed_text(data, text):
    sender = next(p["name"] for p in data["players"] if p["id"] == data["me"])
    signature = f"\n- {sender}"
    return text.removesuffix(signature) + signature


def draft(data, text, *, group=False):
    require(allowed(data, "manage"), ACCESS)
    require(isinstance(text, str) and text.strip(), "Write a text announcement first.")
    config = data["announcement"]
    require(not group or config["connected"], "The announcement group is unavailable.")
    destination = config["title"] if group else "Off"
    if not config["connected"]:
        destination = "Unavailable (no group linked)"
    count = len(targets(data))
    preview = (
        f"Announcement preview\nPrivate recipients: {count} (members, admins and guests)\n"
        f"Telegram group: {destination}\n\n{signed_text(data, text)}"
    )
    require(
        len(preview) <= 4000,
        "This announcement is too long to preview. Shorten it and try again.",
    )
    cmd = dict(kind="announcement", text=text, group=group, count=count)
    return dict(preview=preview, actions=[cmd], connected=config["connected"])


def buttons(cmd, connected, token):
    rows = [[("Edit message", f"announce_edit:{token}")]]
    if connected:
        label = "Exclude Telegram group" if cmd["group"] else "Include Telegram group"
        rows.append([(label, f"announce_group:{token}")])
    rows.append(
        [("Confirm & Send", f"confirm:{token}"), ("Cancel", f"discard:{token}")]
    )
    return rows
