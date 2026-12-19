"""Build reviewed, actor-bound changes from the visible snapshot. No model has a commit tool."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field

from .attendance import Event, EventDescription, Reply
from .core import allowed, require
from .overview import attendance_rows
from .player_profile import name_key
from .roster import Command, Group, Invite, Label, Revoke, SavePlayer


class Vote(Command):
    entry: int
    answer: Literal["yes", "limited", "no", "clear"] | None = None
    timing: Literal["arrival", "departure", "range"] | None = None
    arrival: str | None = None
    departure: str | None = None
    remark: str | None = None
    minutes_late: int | None = Field(default=None, ge=0, le=1439)


class Create(Command):
    start: str
    location: Label
    title: Label | None = None
    event_type: Literal["Training", "Scrim", "Tournament", "Cohesion"] = "Training"
    end: str | None = None
    description: EventDescription | None = None


class Rename(Command):
    entry: int
    title: Label


class Edit(Command):
    entry: int
    location: Label | None = None
    start: str | None = None
    end: str | None = None
    event_type: Literal["Training", "Scrim", "Tournament", "Cohesion"] | None = None
    description: EventDescription | None = None


class Status(Command):
    entry: int
    action: Literal["cancel", "restore"]


EVENT_TOOLS = {
    "draft_new_events": Create,
    "draft_renames": Rename,
    "draft_event_edits": Edit,
    "draft_event_status": Status,
}


class Team(Command):
    action: Literal[
        "approve",
        "invite",
        "revoke_guest",
        "add_to_group",
        "remove_from_group",
        "create_group",
    ]
    entry: int | None = None
    person: Label | None = None
    group: Label | None = None


class Notice(Command):
    action: Literal["remind", "notify"]
    entry: int
    audience: Literal["everyone", "group"]
    channel: Literal["private", "group"] | None = None
    group: Label | None = None
    send_at: str | None = Field(
        default=None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"
    )


def calendar(data):
    return sorted(
        (e for e in data["events"] if data["role"] != "guest" or not e["cancelled"]),
        key=lambda e: e["start"],
    )


def entry(events, index):
    require(index and 1 <= index <= len(events), "Which event do you mean?")
    return events[index - 1]


def label(e):
    return f"{event_name(e)} · {e['location']}"


def clock_time(value):
    hour, minute = map(int, value.split(":"))
    minutes = f":{minute:02d}" if minute else ""
    return f"{hour % 12 or 12}{minutes}{'am' if hour < 12 else 'pm'}"


def when(value, *, include_year=False):
    date = datetime.fromisoformat(value)
    year = f" {date.year}" if include_year else ""
    return f"{date:%A} {date.day} {date:%b}{year} {clock_time(value[11:16])}"


def event_name(event):
    return f"{event['title']} on {when(event['start'])}"


RSVP_LABELS = {"yes": "Yes", "no": "No", "limited": "Limited (0.5)", "": "Unanswered"}
CONFIRM_HINT = "Tap Confirm to go ahead."
DISCARDED = "I’ve discarded that draft. You can start a new one whenever you’re ready."


def unique(rows, name, *, kind="full"):
    key = name_key(name) if name else ""
    matches = [
        p
        for p in rows
        if key
        and key in {name_key(value) for value in [p["name"], *p.get("aliases", [])]}
    ]
    require(
        len(matches) == 1,
        "Which group do you mean? Please send its name as it appears in Alliance."
        if kind == "group"
        else "Who do you mean? Please send the full name as it appears on the roster.",
    )
    return matches[0]


def vote(data, e, item, prior):
    require(not e["cancelled"], "That event is cancelled.")
    old = next(
        (
            r
            for r in data["replies"]
            if r["player"] == data["me"] and r["event"] == e["id"]
        ),
        {},
    )
    arrival = item.arrival is not None or item.minutes_late is not None
    departure = item.departure is not None
    require(
        item.answer is not None or item.remark is not None or arrival or departure,
        "What would you like to change about your RSVP?",
    )
    require(
        (arrival, departure)
        == (item.timing in ("arrival", "range"), item.timing in ("departure", "range")),
        "Please confirm which times to change. For a range give both arrival and departure.",
    )
    if item.timing == "range":
        require(
            bool(item.arrival or item.minutes_late is not None) == bool(item.departure),
            "Please specify both ends of the time range.",
        )
    if item.answer == "clear":
        require(
            not arrival and not departure and item.remark is None,
            "Clear the RSVP or edit it separately.",
        )
    base = prior or old
    answer = item.answer if item.answer is not None else base.get("answer")
    require(answer, "Please choose Yes, No or 0.5.")
    if answer == "clear":
        answer = ""
    fields = {
        k: base.get(k) or "" if getattr(item, k) is None else getattr(item, k)
        for k in ("arrival", "departure", "remark")
    }
    if answer == "limited" and (item.answer == "limited" or item.remark is not None):
        require(
            fields["remark"].strip()
            and (item.remark is not None or base.get("answer") == "limited"),
            "Limited (0.5) needs a remark. Send your RSVP again with the remark you’d like to share.",
        )
    if item.minutes_late is not None:
        require(item.arrival is None, "Specify an arrival or a delay.")
        start = datetime.fromisoformat(e["start"])
        arrival = start + timedelta(minutes=item.minutes_late)
        require(arrival.date() == start.date(), "Please clarify the arrival date.")
        fields["arrival"] = arrival.strftime("%H:%M")
    if answer in ("", "no"):
        require(
            not item.arrival and not item.departure and item.minutes_late is None,
            "Times require attendance.",
        )
        fields.update(arrival="", departure="")
    if not answer:
        fields["remark"] = ""
    cmd = Reply(
        kind="reply",
        event=e["id"],
        event_version=e["version"],
        version=old.get("version", 0),
        answer=answer,
        **fields,
    )
    if not e["end"] or e["start"][:10] == e["end"][:10]:
        require(
            not cmd.departure or cmd.departure > e["start"][11:],
            "Departure must be after the start.",
        )
        require(
            not e["end"] or not cmd.arrival or cmd.arrival < e["end"][11:],
            "Arrival must be before the end.",
        )
    change = cmd.model_dump()
    changes = rsvp_changes(old, change)
    if not changes:
        changes = [
            f"Your RSVP is already set to {RSVP_LABELS[answer]}."
            if answer
            else "Your RSVP is already clear."
        ]
    return change, label(e) + "\n" + "\n".join(changes)


def rsvp_changes(before, after):
    changes = differences(
        before,
        dict(after, remark=after["remark"].strip()),
        {"arrival": "Arrival", "departure": "Departure", "remark": "Remark"},
        {"arrival": clock_time, "departure": clock_time},
    )
    previous = before.get("answer") or ""
    answer = after["answer"]
    if previous != answer:
        changes.insert(0, f"RSVP · {RSVP_LABELS[previous]} → {RSVP_LABELS[answer]}")
    return changes


def differences(before, after, labels, formatters=None):
    lines = []
    for key, label in labels.items():
        old, new = before.get(key) or "", after.get(key) or ""
        if old != new:
            formatter = formatters.get(key) if formatters else None
            old = formatter(old) if formatter and old else old
            new = formatter(new) if formatter and new else new
            lines.append(f"{label} · {old or 'unset'} → {new or 'unset'}")
    return lines


EVENT_FIELDS = {
    "title": "Title",
    "event_type": "Type",
    "start": "Start",
    "end": "End",
    "location": "Venue",
    "description": "Description",
}


def edit(events, item, local):
    if isinstance(item, Create):
        base = item.model_dump(exclude_none=True)
        base.setdefault("title", item.event_type)
        original = None
    else:
        original = entry(events, item.entry)
        require(original["start"] > local, "Only upcoming events can be changed here.")
        if isinstance(item, Status):
            require(
                bool(original["cancelled"]) == (item.action == "restore"),
                "Check the current cancellation status.",
            )
            return dict(
                kind=item.action, event=original["id"], version=original["version"]
            ), f"I can {item.action} {label(original)}."
        require(not original["cancelled"], "That event is cancelled.")
        base = {
            k: original[k] for k in ("id", "version", *EVENT_FIELDS) if k in original
        }
        changes = item.model_dump(exclude={"entry"}, exclude_none=True)
        if "start" in changes and base["end"] and "end" not in changes:
            duration = datetime.fromisoformat(base["end"]) - datetime.fromisoformat(
                base["start"]
            )
            changes["end"] = (
                datetime.fromisoformat(changes["start"]) + duration
            ).isoformat(timespec="minutes")
        base.update(changes)
    cmd = Event(kind="event", **base)
    require(cmd.start > local, "Choose a future time.")
    require(
        not any(ev["id"] != cmd.id and ev["start"] == cmd.start for ev in events),
        "That time is already reserved.",
    )
    if original is None:
        lines = [f"Add {label(base)} ({cmd.event_type})"]
        if cmd.end:
            lines.append(f"Ends {when(cmd.end)}")
        if cmd.description:
            lines.append(f"Description · {cmd.description}")
        return cmd.model_dump(), "\n".join(lines)
    updated = cmd.model_dump()
    before, after = dict(original), dict(updated)
    for key in ("start", "end"):
        old, new = original[key], updated[key]
        include_year = bool(old and new and old[:4] != new[:4])
        if old:
            before[key] = when(old, include_year=include_year)
        if new:
            after[key] = when(new, include_year=include_year)
    lines = differences(before, after, EVENT_FIELDS)
    require(lines, "Those event details are already up to date.")
    return updated, "Update " + label(original) + "\n" + "\n".join(lines)


def player_command(person, role, groups):
    return SavePlayer(
        kind="player",
        role=role,
        groups=sorted(groups),
        active=bool(person["active"]),
        **{k: person[k] for k in ("id", "name", "gender", "version")},
    ).model_dump()


def membership_scope(data, player_ids, group_id):
    players = {player["id"]: player for player in data["players"]}
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    return dict(
        group=group,
        players=[
            dict(
                id=pid,
                version=players[pid]["version"],
                groups=sorted(players[pid]["groups"]),
            )
            for pid in sorted(player_ids)
            if pid in players
        ],
    )


def membership_changes(data, items):
    first = items[0]
    require(first.group, "Which group should I update?")
    group = unique(data["groups"], first.group, kind="group")
    add = first.action == "add_to_group"
    seen = set()
    actions = []
    unchanged = []
    for item in items:
        require(
            item.action == first.action
            and item.group
            and item.group.casefold() == group["name"].casefold()
            and item.entry is None,
            "Choose one group and either add or remove players in each request.",
        )
        person = unique(data["players"], item.person)
        require(
            person["role"] in ("member", "admin"),
            "Only approved team members can be assigned to groups.",
        )
        require(person["id"] not in seen, "List each player only once.")
        seen.add(person["id"])
        groups = set(person["groups"])
        if (group["id"] in groups) == add:
            unchanged.append(person["name"])
            continue
        (groups.add if add else groups.remove)(group["id"])
        actions.append(player_command(person, person["role"], groups))
    require(actions, "All requested memberships are already up to date.")
    count = len(actions)
    verb, direction = ("add", "to") if add else ("remove", "from")
    if count == 1:
        lines = [f"I can {verb} {actions[0]['name']} {direction} {group['name']}."]
    else:
        lines = [f"I can {verb} {count} players {direction} {group['name']}."]
        lines.extend("• " + action["name"] for action in actions)
    if unchanged:
        lines.append("Already up to date: " + ", ".join(unchanged))
    return reviewed(actions, ["\n".join(lines)]) | {
        "membership": membership_scope(data, seen, group["id"])
    }


def team(data, events, item, local):
    action = item.action
    if action == "create_group":
        require(
            item.group
            and not any(
                g["name"].casefold() == item.group.casefold() for g in data["groups"]
            ),
            "Choose a new group name.",
        )
        return Group(
            kind="group", name=item.group
        ).model_dump(), f"I can create a group called {item.group}."
    if action == "approve":
        person = unique(data["players"], item.person)
        require(
            person.get("registration_status") == "submitted",
            "This player needs to submit a registration in chat first.",
        )
        return player_command(
            person, "member", person["groups"]
        ), f"I can approve {person['name']} as a team member."
    e = entry(events, item.entry)
    require(
        not e["cancelled"] and e["start"] > local, "Select an upcoming active event."
    )
    if action == "invite":
        return Invite(
            kind="invite", event=e["id"], version=e["version"]
        ).model_dump(), "I can create a guest invitation for " + label(e) + "."
    if action == "revoke_guest":
        person = unique(data["players"], item.person)
        invites = [
            i
            for i in data["invites"]
            if i["player"] == person["id"] and i["event"] == e["id"]
        ]
        require(len(invites) == 1, "No matching invitation.")
        return Revoke(
            kind="revoke", id=invites[0]["id"]
        ).model_dump(), f"I can revoke {person['name']}’s invitation to {label(e)}."
    require(isinstance(item, Notice))
    require(
        (item.audience == "group") == bool(item.group),
        "Choose everyone or specify one group.",
    )
    group = unique(data["groups"], item.group, kind="group") if item.group else None
    gid = group["id"] if group else None
    audience = group["name"] if group else "Everyone"
    if item.send_at:
        datetime.strptime(item.send_at, "%Y-%m-%dT%H:%M")
        require(
            local < item.send_at < e["start"], "Choose a future time before the event."
        )
    channel = item.channel or ("group" if action == "notify" else "private")
    require(
        action != "notify" or channel == "group",
        "Event updates go to the announcement group.",
    )
    destination = data.get("announcement") or {}
    if channel == "group":
        require(
            destination.get("connected"),
            "Ask the owner to link an announcement group in /admin first.",
        )
    targets = [
        p
        for p, r in attendance_rows(data, e)
        if p["telegram_id"] > 0
        and (not gid or gid in p["groups"])
        and (
            not r.get("answer")
            if action == "remind"
            else r.get("answer") in ("yes", "limited")
        )
    ]
    require(
        targets,
        "Nobody in that audience needs this message. Try another group or event.",
    )
    description = "RSVP reminder" if action == "remind" else "Event update"
    recipients = "awaiting an RSVP" if action == "remind" else "attending"
    send_time = when(item.send_at) if item.send_at else "after you confirm"
    people = "person" if len(targets) == 1 else "people"
    line = (
        f"{description} · {label(e)}\n"
        f"{audience} · {len(targets)} {people} {recipients}\n"
    )
    if channel == "group":
        line += f"Post once to {destination['title']} {send_time}. Everyone in the Telegram group can read it."
    else:
        line += f"Send private messages {send_time}."
        names = ", ".join(p["name"] for p in targets)
        if len(line) + len(names) < 3200:
            line += "\n" + names
    return dict(
        kind=action,
        channel=channel,
        generation=destination.get("generation"),
        roster_name=group["name"] if group else None,
        event=e["id"],
        version=e["version"],
        group=gid,
        send_at=item.send_at,
        targets=[p["id"] for p in targets],
    ), line


def reviewed(actions, lines):
    preview = "\n\n".join([*lines, CONFIRM_HINT])
    require(
        len(preview) <= 3300,
        "That’s a lot to review in one message. Could you split it into smaller batches?",
    )
    return dict(actions=actions, preview=preview)


def build(data, local, tool, items, previous=None):
    require(allowed(data, "reply"))
    require(
        type(items) is list and 1 <= len(items) <= 32, "Review 1 to 32 changes at once."
    )
    events = calendar(data)
    if tool != "draft_rsvps":
        require(allowed(data, "manage"))
    if tool in ("draft_team", "draft_notice"):
        model = Notice if tool == "draft_notice" else Team
        changes = [model.model_validate(raw) for raw in items]
        if changes[0].action in ("add_to_group", "remove_from_group"):
            return membership_changes(data, changes)
        require(
            len(changes) == 1,
            "Only group membership changes can include multiple players. Request other team actions separately.",
        )
        cmd, line = team(data, events, changes[0], local)
        return reviewed([cmd], [line])
    prior = {
        c["event"]: c
        for c in (previous or {}).get("actions", [])
        if c["kind"] == "reply"
    }
    actions = []
    lines = []
    seen = set()
    for raw in items:
        if tool == "draft_rsvps":
            item = Vote.model_validate(raw)
            e = entry(events, item.entry)
            require(e["start"] > local, "Choose an upcoming event.")
            cmd, line = vote(data, e, item, prior.get(e["id"]))
            key = e["id"]
        else:
            require(tool in EVENT_TOOLS, "Unknown event action.")
            change = EVENT_TOOLS[tool].model_validate(raw)
            if (
                isinstance(change, Status)
                and change.action == "cancel"
                and entry(events, change.entry)["cancelled"]
            ):
                continue
            cmd, line = edit(events, change, local)
            key = cmd.get("event") or cmd.get("id") or cmd["start"]
        require(key not in seen, "Choose one change per event.")
        seen.add(key)
        actions.append(cmd)
        lines.append(line)
    require(actions, "Those events are already cancelled.")
    if tool in EVENT_TOOLS and tool != "draft_new_events":
        require(
            len({a["kind"] for a in actions}) == 1,
            "Review one event operation at a time.",
        )
    return reviewed(actions, lines)
