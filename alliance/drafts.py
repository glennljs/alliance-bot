"""Build reviewed, actor-bound changes from the visible snapshot. No model has a commit tool."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field

from .attendance import Event, Reply
from .core import allowed, require
from .overview import attendance_rows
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


class Rename(Command):
    entry: int
    title: Label


class Edit(Command):
    entry: int
    location: Label | None = None
    start: str | None = None
    end: str | None = None
    event_type: Literal["Training", "Scrim", "Tournament", "Cohesion"] | None = None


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
    return f"{e['start'].replace('T', ' ')} · {e['title']} · {e['location']}"


def unique(rows, name, *, kind="full"):
    matches = [p for p in rows if name and p["name"].casefold() == name.casefold()]
    require(len(matches) == 1, f"Please specify a unique {kind} name.")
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
    changes = differences(
        old,
        cmd.model_dump(),
        {
            "answer": "RSVP",
            "arrival": "Arrival",
            "departure": "Departure",
            "remark": "Remark",
        },
    )
    if not changes:
        changes = [f"RSVP already {answer or 'unanswered'} · no change"]
    return cmd.model_dump(), label(e) + "\n" + "\n".join(changes)


def differences(before, after, labels):
    return [
        f"{label} · {before.get(key) or 'unset'} → {after.get(key) or 'unset'}"
        for key, label in labels.items()
        if (before.get(key) or "") != (after.get(key) or "")
    ]


EVENT_FIELDS = {
    "title": "Title",
    "event_type": "Type",
    "start": "Start",
    "end": "End",
    "location": "Venue",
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
            ), f"{item.action.capitalize()} · {label(original)}"
        require(not original["cancelled"], "That event is cancelled.")
        base = {k: original[k] for k in ("id", "version", *EVENT_FIELDS)}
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
        return cmd.model_dump(), f"Create · {label(base)} ({cmd.event_type})" + (
            f" until {cmd.end}" if cmd.end else ""
        )
    lines = differences(original, cmd.model_dump(), EVENT_FIELDS)
    require(lines, "Those event details are already up to date.")
    return cmd.model_dump(), "Update · " + label(original) + "\n" + "\n".join(lines)


def player_command(person, role, groups):
    return SavePlayer(
        kind="player",
        role=role,
        groups=sorted(groups),
        active=bool(person["active"]),
        **{k: person[k] for k in ("id", "name", "gender", "version")},
    ).model_dump()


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
    lines = [
        f"{'Add' if add else 'Remove'} {count} {'player' if count == 1 else 'players'} {'to' if add else 'from'} {group['name']}"
    ]
    lines.extend("• " + action["name"] for action in actions)
    if unchanged:
        lines.append("Already up to date · " + ", ".join(unchanged))
    lines.append("Other group memberships stay unchanged.")
    return actions, lines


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
        ).model_dump(), f"Create group · {item.group}"
    if action == "approve":
        person = unique(data["players"], item.person)
        require(
            person["role"] == "pending", "Only pending registrations can be approved."
        )
        return player_command(
            person, "member", person["groups"]
        ), f"Approve {person['name']} as member"
    e = entry(events, item.entry)
    require(
        not e["cancelled"] and e["start"] > local, "Select an upcoming active event."
    )
    if action == "invite":
        return Invite(
            kind="invite", event=e["id"], version=e["version"]
        ).model_dump(), "Create guest invitation · " + label(e)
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
        ).model_dump(), f"Revoke {person['name']} · {label(e)}"
    require(isinstance(item, Notice))
    require(
        (item.audience == "group") == bool(item.group),
        "Choose everyone or specify one group.",
    )
    group = unique(data["groups"], item.group, kind="group") if item.group else None
    gid = group["id"] if group else None
    audience = "Group · " + group["name"] if group else "Everyone"
    audience += " · unanswered only" if action == "remind" else " · attending only"
    if item.send_at:
        datetime.strptime(item.send_at, "%Y-%m-%dT%H:%M")
        require(
            local < item.send_at < e["start"], "Choose a future time before the event."
        )
    targets = [
        p
        for p, r in attendance_rows(data, e)
        if (not gid or gid in p["groups"])
        and (
            not r.get("answer")
            if action == "remind"
            else r.get("answer") in ("yes", "limited")
        )
    ]
    require(targets, "No matching recipients.")
    line = (
        f"{action.capitalize()} · {audience}\n{label(e)} · {item.send_at or 'now'}\nSend to {len(targets)} · "
        + ", ".join(p["name"] for p in targets)
    )
    return dict(
        kind=action,
        event=e["id"],
        version=e["version"],
        group=gid,
        send_at=item.send_at,
        targets=[p["id"] for p in targets],
    ), line


def reviewed(actions, lines):
    preview = "Review before saving\n" + "\n".join(lines)
    require(len(preview) <= 3300, "Split this into smaller changes.")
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
            return reviewed(*membership_changes(data, changes))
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
